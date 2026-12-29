"""LangGraph tutor: intent → chitchat | SQL | RAG, with memory."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

from langchain_core.documents import Document
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from app.ai.core.action.tool_calls import ANSWER_TOOL_SECONDS
from app.ai.core.caching import system_message
from app.ai.core.decisions import (
    decide_document_grades,
    decide_groundedness,
    decide_intent,
    decide_rerank,
    decide_should_rewrite,
    order_by_noul_scores,
)
from app.ai.core.genui import a2ui_prompt
from app.ai.core.greetings import is_greeting
from app.ai.core.guardrails import run_guarded_tools
from app.ai.core.llm import get_chat_model, get_grader_model, structured_output
from app.ai.core.message_text import (
    dialogue_without_tool_calls,
    visible_assistant_text,
)
from app.ai.core.notes import add_note, unseen_lines, without_lines
from app.ai.core.page import points_at_page, with_page
from app.ai.core.run_record import current_record
from app.ai.core.schemas import GroundedCitation, citation_from_metadata
from app.ai.core.summary import (
    compact,
    recent_messages,
    router_transcript,
    summary_text,
)
from app.ai.rag.rerank import rerank_documents
from app.ai.rag.vectorstore import similarity_search_with_score
from app.ai.tutor.prompts import (
    CHITCHAT_SYSTEM,
    GRADE_PROMPT,
    INTENT_PROMPT,
    INTENT_QUIZ_LINE,
    NO_CONTEXT_HINT,
    REWRITE_PROMPT,
    SUMMARY_FOCUS,
    TUTOR_BASE,
)
from app.ai.tutor.sql_agent import run_sql_agent
from app.ai.tutor.tools import tutor_action_tools
from app.ai.tutor.tools.agent import (
    action_agent_node,
    action_outcome_node,
    await_action_approval,
    check_figures_node,
    complete_card_node,
    execute_action_node,
    inspect_action_tools,
    route_after_action_agent,
    route_after_approval,
    route_after_complete,
    route_after_inspect,
)
from app.ai.tutor.tools.context import get_tool_context, peek_tool_context
from app.ai.tutor.tools.memory import about_memory, looked_up
from app.ai.tutor.ui_gate import wants_ui
from app.core.config import settings
from app.core.logger import logger
from app.services.tutor_memory import recall

_ABOUT_STUDENT = "About this student: "


class RelevantDocuments(BaseModel):
    relevant: list[int] = Field(description="Numbers of the relevant documents")


class IntentRoute(BaseModel):
    route: Literal["chitchat", "sql", "rag", "action"] = Field(
        description="chitchat | sql | rag | action"
    )
    query: str = Field(
        description="The message as a question that makes sense on its own"
    )


def _append_trace(
    left: list[dict[str, Any]] | None, right: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    return (left or []) + (right or [])


class TutorState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    history_version: int
    question: str
    documents: list[Document]
    citations: list[GroundedCitation]
    rewrite_count: int
    subject_id: str | None
    topic_id: str | None
    question_id: str | None
    lesson_id: str | None
    user_id: str | None
    route: str | None
    # Older turns, and the question the messages the model reads start from.
    summary: NotRequired[str]
    summary_from: NotRequired[str | None]
    # Figures in an account answer that no lookup accounts for.
    unverified: NotRequired[list[str]]
    sql_result: str
    decision_trace: Annotated[list[dict[str, Any]], _append_trace]
    decision_meta: dict[str, Any]
    skip_rewrite: bool
    # Noul relevance scores aligned with ``documents`` after grading (for Jev rerank).
    document_scores: list[float]
    pending_action: dict[str, Any] | None
    action_decision: dict[str, Any] | None
    action_result: dict[str, Any] | None


def _milvus_expr(state: TutorState) -> str | None:
    clauses: list[str] = []
    if state.get("subject_id"):
        clauses.append(f'subject_id == "{state["subject_id"]}"')
    if state.get("topic_id"):
        clauses.append(f'topic_id == "{state["topic_id"]}"')
    if state.get("lesson_id"):
        clauses.append(f'lesson_id == "{state["lesson_id"]}"')
    if not clauses:
        return None
    return " and ".join(clauses)


def _latest_user_text(messages: list[BaseMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            content = message.content
            return content if isinstance(content, str) else str(content)
    return ""


def _message_text(message: BaseMessage) -> str:
    return visible_assistant_text(message.content)


def _heuristic_route(question: str) -> str | None:
    text = question.lower().strip()
    if not text:
        return "chitchat"
    if is_greeting(text):
        return "chitchat"
    if text.startswith(("what's the weather", "whats the weather")) and len(text) < 80:
        return "chitchat"
    if about_memory(question):
        return "action"
    action_cues = (
        "study plan",
        "my plan",
        "today's plan",
        "todays plan",
        "study schedule",
        "create a plan",
        "make a plan",
    )
    if any(cue in text for cue in action_cues):
        return "action"
    quiz_cues = (
        "quiz me",
        "quiz on",
        "test me",
        "give me a quiz",
        "a quiz on",
        "practice question",
        "practise question",
    )
    if settings.ai_tutor_a2ui_enabled and any(cue in text for cue in quiz_cues):
        return "action"
    sql_cues = (
        "what subjects",
        "which subjects",
        "list topics",
        "how many topics",
        "what topics",
        "curriculum",
        "which lessons",
        "list lessons",
        "subject list",
    )
    if any(cue in text for cue in sql_cues):
        return "sql"
    return None


async def _llm_intent_route(
    question: str, recent: str, asked: str = ""
) -> tuple[str, str]:
    """The route, and the question as it reads without the chat around it."""
    quiz_line = INTENT_QUIZ_LINE if settings.ai_tutor_a2ui_enabled else ""
    prompt = INTENT_PROMPT.format(
        question=asked or question, recent=recent or "(none)", quiz_line=quiz_line
    )
    try:
        result = await structured_output(get_grader_model(), IntentRoute).ainvoke(
            [{"role": "user", "content": prompt}]
        )
    except Exception:  # noqa: BLE001
        logger.exception("tutor routing failed")
        return "rag", question
    route = getattr(result, "route", "rag")
    query = str(getattr(result, "query", "") or "").strip()
    if route not in ("chitchat", "sql", "rag", "action"):
        route = "rag"
    # Alone, the student's own words are the best query.
    alone = not recent and (not asked or asked == question)
    return route, (question if alone or not query else query)


async def _llm_relevant_documents(
    question: str, documents: list[Document]
) -> list[Document]:
    """One call for the whole batch. If it fails, keep the closest matches."""
    listed = "\n\n".join(
        f"[{number}]\n{doc.page_content[:1500]}"
        for number, doc in enumerate(documents, start=1)
    )
    prompt = GRADE_PROMPT.format(question=question, context=listed)
    try:
        result = await structured_output(get_grader_model(), RelevantDocuments).ainvoke(
            [{"role": "user", "content": prompt}]
        )
        chosen = set(getattr(result, "relevant", None) or [])
    except Exception:  # noqa: BLE001
        logger.exception("document grading failed")
        return documents[: settings.rag_rerank_k]
    return [doc for number, doc in enumerate(documents, start=1) if number in chosen]


async def classify_intent_node(state: TutorState) -> dict[str, Any]:
    question = state.get("question") or _latest_user_text(state["messages"])
    heuristic = _heuristic_route(question)
    if heuristic:
        meta = {
            "node": "classify_intent",
            "source": "heuristic",
            "route": heuristic,
            "confidence": 1.0,
        }
        return {
            "question": question,
            "route": heuristic,
            "decision_meta": meta,
            "decision_trace": [meta],
        }

    recent = router_transcript(state.get("messages") or [])
    meta: dict[str, Any] = {"node": "classify_intent"}
    # Jev only picks a route. A follow-up also needs rewriting to stand alone,
    # and the model does both in one call.
    messages = state.get("messages") or []
    here = points_at_page(question, messages)
    if settings.jev_ready and not recent and not here:
        jev_route, confidence, meta = await decide_intent(question)
        if jev_route is not None:
            return {
                "question": question,
                "route": jev_route,
                "decision_meta": meta,
                "decision_trace": [meta],
            }
        # low confidence or API miss → LLM fallback
        meta = {**meta, "confidence": confidence}
    route, query = await _llm_intent_route(
        question, recent, with_page(question, messages)
    )
    meta = {**meta, "source": "llm", "route": route}
    return {
        "question": query,
        "route": route,
        "decision_meta": meta,
        "decision_trace": [meta],
    }


def route_after_intent(
    state: TutorState,
) -> Literal["chitchat", "sql_agent", "load_memory"]:
    route = state.get("route") or "rag"
    if route == "chitchat":
        return "chitchat"
    if route == "sql":
        return "sql_agent"
    return "load_memory"


def route_after_memory(state: TutorState) -> Literal["action_agent", "retrieve"]:
    return "action_agent" if state.get("route") == "action" else "retrieve"


async def chitchat_node(state: TutorState) -> dict[str, Any]:
    model = get_chat_model()
    history = dialogue_without_tool_calls(recent_messages(state))
    current_record().note_prompt(CHITCHAT_SYSTEM)
    response = await model.ainvoke(
        [system_message(model, CHITCHAT_SYSTEM, summary_text(state)), *history]
    )
    return {"messages": [response], "documents": [], "citations": []}


async def sql_agent_node(state: TutorState) -> dict[str, Any]:
    question = state.get("question") or _latest_user_text(state["messages"])
    try:
        async with asyncio.timeout(ANSWER_TOOL_SECONDS):
            text = await run_sql_agent(
                with_page(question, state.get("messages") or []),
                recent=router_transcript(state.get("messages") or []),
            )
    except Exception:  # noqa: BLE001
        logger.exception("SQL agent failed")
        text = (
            "I could not query the curriculum catalogue right now. "
            "Try asking about a subject or topic by name."
        )
    return {
        "sql_result": text,
        "messages": [AIMessage(content=text)],
        "documents": [],
        "citations": [],
    }


async def load_memory_node(state: TutorState) -> dict[str, Any]:
    """Note what the student let Astra remember on the question it matters to.

    What they have since changed or deleted is taken out of earlier notes."""
    ctx = peek_tool_context()
    messages = state.get("messages") or []
    if ctx is None or not messages or not isinstance(messages[-1], HumanMessage):
        return {}
    question = state.get("question") or _latest_user_text(messages)
    try:
        known, told = await recall(ctx.session, ctx.user_id, question)
        await ctx.session.commit()
    except Exception:  # noqa: BLE001
        logger.exception("reading tutor memories failed")
        await ctx.session.rollback()
        return {}
    keep = {_ABOUT_STUDENT + text for text in known}
    changed: dict[str, BaseMessage] = {}
    current: list[BaseMessage] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            cleaned = without_lines(
                message,
                lambda line: line.startswith(_ABOUT_STUDENT) and line not in keep,
            )
            if cleaned is not message:
                changed[str(message.id)] = message = cleaned
        current.append(message)
    asked = cast(HumanMessage, current[-1])
    fresh = unseen_lines(
        recent_messages({**state, "messages": current}),
        [_ABOUT_STUDENT + text for text in told],
    )
    if fresh:
        changed[str(asked.id)] = add_note(asked, "\n".join(fresh))
    return {"messages": list(changed.values())} if changed else {}


async def compact_node(state: TutorState) -> dict[str, Any]:
    return await compact(state, lambda: get_grader_model(), focus=SUMMARY_FOCUS)


async def retrieve_node(state: TutorState) -> dict[str, Any]:
    query = state.get("question") or _latest_user_text(state["messages"])
    # The index client is synchronous, so it gets a thread.
    scored = await asyncio.to_thread(
        similarity_search_with_score,
        query,
        k=settings.rag_retrieve_k,
        expr=_milvus_expr(state),
    )
    scored.sort(key=lambda item: item[1])
    documents = [doc for doc, _ in scored]
    qid = state.get("question_id")
    if qid:
        documents.sort(
            key=lambda doc: 0 if doc.metadata.get("question_id") == qid else 1
        )
    return {
        "question": query,
        "documents": documents,
        "skip_rewrite": False,
        "document_scores": [],
    }


async def grade_documents_node(state: TutorState) -> dict[str, Any]:
    question = state["question"]
    documents = list(state.get("documents") or [])[: settings.rag_retrieve_k]
    trace: list[dict[str, Any]] = []
    kept: list[Document] = []
    kept_scores: list[float] = []
    skip_rewrite = False

    if settings.jev_ready and documents:
        texts = [doc.page_content for doc in documents]
        scores, meta = await decide_document_grades(question, texts)
        trace.append(meta)
        if any(s is not None for s in scores):
            threshold = settings.jev_grade_noul_threshold
            for doc, score in zip(documents, scores, strict=False):
                if score is not None and score >= threshold:
                    kept.append(doc)
                    kept_scores.append(score)
        else:
            # full API miss → LLM fallback
            kept = await _llm_relevant_documents(question, documents)
            trace.append(
                {
                    "node": "grade_documents",
                    "source": "llm",
                    "detail": {"count": len(documents)},
                }
            )
    else:
        if documents:
            kept = await _llm_relevant_documents(question, documents)
        trace.append(
            {
                "node": "grade_documents",
                "source": "llm" if documents else "empty",
                "detail": {"count": len(documents)},
            }
        )

    if (
        not kept
        and state.get("rewrite_count", 0) < settings.rag_max_rewrite_loops
        and settings.jev_ready
    ):
        should_rewrite, rewrite_meta = await decide_should_rewrite(
            question, rewrite_count=state.get("rewrite_count", 0)
        )
        trace.append(rewrite_meta)
        if should_rewrite is False:
            skip_rewrite = True
        # None (API fail) → allow rewrite (fail-open to existing loop)

    meta = trace[-1] if trace else {"node": "grade_documents", "source": "empty"}
    return {
        "documents": kept,
        "document_scores": kept_scores,
        "skip_rewrite": skip_rewrite,
        "decision_meta": meta,
        "decision_trace": trace,
    }


def route_after_grade(
    state: TutorState,
) -> Literal["rerank", "rewrite_question"]:
    if state.get("documents"):
        return "rerank"
    if state.get("skip_rewrite"):
        return "rerank"
    if state.get("rewrite_count", 0) >= settings.rag_max_rewrite_loops:
        return "rerank"
    return "rewrite_question"


async def rewrite_question_node(state: TutorState) -> dict[str, Any]:
    model = get_grader_model()
    prompt = REWRITE_PROMPT.format(question=state["question"])
    response = await model.ainvoke([{"role": "user", "content": prompt}])
    rewritten = visible_assistant_text(response.content)
    return {
        "question": rewritten.strip() or state["question"],
        "rewrite_count": state.get("rewrite_count", 0) + 1,
        "skip_rewrite": False,
    }


async def rerank_node(state: TutorState) -> dict[str, Any]:
    """Reorder graded docs by Jev Noul (prefer grade scores); else legacy reranker."""
    docs = list(state.get("documents") or [])
    question = state.get("question") or ""
    top_k = settings.rag_rerank_k
    scores = list(state.get("document_scores") or [])
    meta: dict[str, Any]
    top: list[Document]
    ordered_scores: list[float] = []

    if docs and scores and len(scores) == len(docs):
        top, ordered_scores = order_by_noul_scores(docs, scores, top_k=top_k)
        meta = {
            "node": "rerank",
            "source": "jev",
            "detail": {
                "from": "grade_scores",
                "top_k": top_k,
                "kept": len(top),
                "scores": ordered_scores,
            },
        }
    elif docs and settings.jev_ready:
        texts = [doc.page_content for doc in docs]
        indices, ordered_scores, meta = await decide_rerank(
            question, texts, top_k=top_k
        )
        if indices:
            top = [docs[i] for i in indices]
        else:
            top = await asyncio.to_thread(rerank_documents, question, docs)
            meta = {
                "node": "rerank",
                "source": "fallback",
                "detail": {"reason": "jev_miss", "kept": len(top)},
            }
            ordered_scores = []
    else:
        top = await asyncio.to_thread(rerank_documents, question, docs)
        meta = {
            "node": "rerank",
            "source": "configured" if settings.reranker_model else "truncate",
            "detail": {"kept": len(top)},
        }

    citations = [
        citation_from_metadata(doc.metadata, excerpt=doc.page_content) for doc in top
    ]
    return {
        "documents": top,
        "document_scores": ordered_scores,
        "citations": citations,
        "decision_meta": meta,
        "decision_trace": [meta],
    }


def _with_sources(question: BaseMessage, docs: list[Document]) -> HumanMessage:
    """The current question with its excerpts. They are not stored: the next
    turn finds its own, and the chat before this message stays the same."""
    if docs:
        found = "\n\n---\n\n".join(
            f"[{doc.metadata.get('title') or doc.metadata.get('source_type')}] "
            f"{doc.page_content}"
            for doc in docs
        )
    else:
        found = NO_CONTEXT_HINT
    return HumanMessage(
        content=f"<sources>\n{found}\n</sources>\n\n{question.content}",
        id=question.id,
    )


async def generate_answer_node(state: TutorState) -> dict[str, Any]:
    """Answer with retrieved context when available; otherwise answer directly."""
    docs = state.get("documents") or []
    model = get_chat_model()
    history = dialogue_without_tool_calls(recent_messages(state))
    if history and isinstance(history[-1], HumanMessage):
        history[-1] = _with_sources(history[-1], docs)
    prompt = TUTOR_BASE
    if settings.ai_tutor_a2ui_enabled and wants_ui(
        _latest_user_text(state["messages"])
    ):
        # Only taught the cards when the question asks for one; otherwise plain
        # text is faster and cheaper.
        prompt = f"{prompt}\n\n{a2ui_prompt()}"
    current_record().note_prompt(prompt)
    response = await model.ainvoke(
        [system_message(model, prompt, summary_text(state)), *history]
    )
    return {
        "messages": [response],
        "citations": (state.get("citations") or []) if docs else [],
    }


async def action_tools_node(state: TutorState) -> dict[str, Any]:
    ctx = get_tool_context()
    messages = state.get("messages") or []
    ctx.asked = _latest_user_text(messages)
    ctx.looked_up = looked_up(messages)
    return await run_guarded_tools(
        cast(dict[str, Any], state),
        tutor_action_tools(),
        audience="student",
        session=ctx.session,
    )


async def ground_answer_node(state: TutorState) -> dict[str, Any]:
    """Drop citations when the answer is not supported by retrieved context.

    Does not block the reply — empty retrieval already falls back to a direct
    academic answer in ``generate_answer``.
    """
    if state.get("route") in ("chitchat", "sql"):
        return {}
    docs = state.get("documents") or []
    if not docs:
        return {}

    answer = ""
    for message in reversed(state.get("messages") or []):
        if isinstance(message, AIMessage):
            answer = _message_text(message)
            break
    if not answer:
        return {}

    question = state.get("question") or ""
    context = "\n\n---\n\n".join(doc.page_content[:2000] for doc in docs)
    if not settings.jev_ready:
        return {}

    grounded, _noul, meta = await decide_groundedness(question, context, answer)
    if grounded is False:
        return {
            "citations": [],
            "decision_meta": meta,
            "decision_trace": [meta],
        }
    return {
        "decision_meta": meta,
        "decision_trace": [meta],
    }


def build_tutor_graph(checkpointer=None):
    graph = StateGraph(TutorState)
    graph.add_node("classify_intent", classify_intent_node)
    graph.add_node("chitchat", chitchat_node)
    graph.add_node("sql_agent", sql_agent_node)
    graph.add_node("load_memory", load_memory_node)
    graph.add_node("retrieve", retrieve_node)
    graph.add_node("grade_documents", grade_documents_node)
    graph.add_node("rewrite_question", rewrite_question_node)
    graph.add_node("rerank", rerank_node)
    graph.add_node("generate_answer", generate_answer_node)
    graph.add_node("ground_answer", ground_answer_node)
    graph.add_node("compact", compact_node)
    graph.add_node("action_agent", cast(Any, action_agent_node))
    graph.add_node("action_tools", action_tools_node)
    graph.add_node("inspect_action_tools", cast(Any, inspect_action_tools))
    graph.add_node("complete_card", cast(Any, complete_card_node))
    graph.add_node("await_action_approval", cast(Any, await_action_approval))
    graph.add_node("check_figures", cast(Any, check_figures_node))
    graph.add_node("execute_action", cast(Any, execute_action_node))
    graph.add_node("action_outcome", cast(Any, action_outcome_node))

    graph.add_edge(START, "classify_intent")
    graph.add_conditional_edges("classify_intent", route_after_intent)
    graph.add_edge("chitchat", "compact")
    graph.add_edge("sql_agent", "compact")
    graph.add_conditional_edges("action_agent", route_after_action_agent)
    graph.add_edge("action_tools", "inspect_action_tools")
    graph.add_conditional_edges("inspect_action_tools", route_after_inspect)
    graph.add_conditional_edges("complete_card", cast(Any, route_after_complete))
    graph.add_conditional_edges("await_action_approval", route_after_approval)
    graph.add_edge("check_figures", "action_outcome")
    graph.add_edge("execute_action", "action_outcome")
    graph.add_edge("action_outcome", "compact")
    graph.add_conditional_edges("load_memory", route_after_memory)
    graph.add_edge("retrieve", "grade_documents")
    graph.add_conditional_edges("grade_documents", route_after_grade)
    graph.add_edge("rewrite_question", "retrieve")
    graph.add_edge("rerank", "generate_answer")
    graph.add_edge("generate_answer", "ground_answer")
    graph.add_edge("ground_answer", "compact")
    graph.add_edge("compact", END)

    return graph.compile(checkpointer=checkpointer)


_compiled = None


def get_tutor_graph(checkpointer=None):
    global _compiled
    if checkpointer is not None:
        return build_tutor_graph(checkpointer=checkpointer)
    if _compiled is None:
        _compiled = build_tutor_graph()
    return _compiled
