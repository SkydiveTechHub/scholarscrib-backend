"""Student-facing AI tutor chat services."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from functools import partial
from typing import Any, cast

from fastapi_pagination.ext.sqlalchemy import apaginate
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.core.action.tool_calls import tool_context
from app.ai.core.checkpointer import get_checkpointer
from app.ai.core.claims import (
    Claim,
    active_run,
    claim_thread,
    held_thread,
    is_busy,
    run_active,
)
from app.ai.core.conversation import (
    HISTORY_VERSION,
    last_answer,
    replace_last_answer,
    turn_messages,
)
from app.ai.core.genui import (
    A2uiTurn,
    has_a2ui_markup,
    reply_or_apology,
    strip_a2ui,
)
from app.ai.core.genui.build import SurfaceCollector
from app.ai.core.genui.legacy import legacy_ui_to_a2ui
from app.ai.core.grounding import figure_notice
from app.ai.core.guardrails import (
    apply_output_guard,
    canned_reply,
    guard_input,
    guard_output,
)
from app.ai.core.llm import get_grader_model
from app.ai.core.message_text import visible_assistant_text
from app.ai.core.run_record import (
    current_record,
    failure_code,
    record_call,
    record_stream,
)
from app.ai.core.runs import KEY_EVENTS
from app.ai.core.stream_control import (
    begin_stream,
    end_stream,
    request_stop,
    should_stop,
    watch_for_stop,
)
from app.ai.core.stream_events import (
    ToolTracker,
    a2ui_from_events,
    interpret_graph_event,
    is_stale_run,
    partial_from_events,
)
from app.ai.core.streaming import beat_loop, finish_regardless, spawn_run, within
from app.ai.core.titles import TitleWriter, needs_title
from app.ai.rag.vectorstore import require_rag
from app.ai.tutor.graph import TutorState, get_tutor_graph
from app.ai.tutor.limits import enforce_tutor_quota
from app.ai.tutor.page import tutor_page
from app.ai.tutor.prompts import TITLE_PROMPT
from app.ai.tutor.proposals import public_proposal, resume_command
from app.ai.tutor.runs import (
    RunLog,
    TutorRun,
    grace_before_clear,
    hub,
    replay_cursor,
    should_clear_stored_run,
    visible_active_run,
)
from app.ai.tutor.surfaces import (
    proposal_outcome,
    proposal_surface,
    surface_for_tool,
)
from app.ai.tutor.tools.context import (
    load_tool_context,
    reset_tool_context,
    set_tool_context,
)
from app.ai.tutor.tracing import with_tutor_trace
from app.api.schemas import (
    AstraPageIn,
    TutorActionResumeIn,
    TutorFeedbackIn,
    TutorMessageIn,
    TutorThreadCreateIn,
)
from app.core.config import settings
from app.core.errors import ApiError
from app.core.ids import cuid
from app.core.logger import logger
from app.core.timeutil import utcnow
from app.database.db import async_session
from app.database.models.chat import ChatFeedback, ChatMessage, ChatThread
from app.database.repositories.chat import (
    chat_feedback_repository,
    chat_messages_repository,
    chat_threads_repository,
)
from app.database.repositories.curriculum import (
    lessons_repository,
    topics_repository,
)
from app.database.repositories.question import questions_repository
from app.services.product_events import capture

_ANSWER_NODES = frozenset(
    {"generate_answer", "chitchat", "sql_agent", "action_agent", "action_outcome"}
)
# ``check_figures`` replaces an answer it rewrote, without streaming it again.
RECURSION_LIMIT = 40
_FINAL_NODES = _ANSWER_NODES | {"check_figures"}


def _thread_out(thread: ChatThread, messages: list[ChatMessage] | None = None) -> dict:
    payload: dict[str, Any] = {
        "id": thread.id,
        "title": thread.title,
        "subjectId": thread.subject_id,
        "topicId": thread.topic_id,
        "questionId": thread.question_id,
        "lessonId": thread.lesson_id,
        "examType": thread.exam_type,
        "examYear": thread.exam_year,
        "archived": thread.archived,
        "activeRun": visible_active_run(thread),
        "createdAt": thread.created_at.isoformat() if thread.created_at else None,
        "updatedAt": thread.updated_at.isoformat() if thread.updated_at else None,
    }
    if messages is not None:
        payload["messages"] = [_message_out(m) for m in messages]
    return payload


def _message_out(message: ChatMessage) -> dict:
    return {
        "id": message.id,
        "role": message.role,
        "content": message.content,
        "groundedOn": message.grounded_on or [],
        # Messages saved before A2UI keep their cards: converted on read.
        "a2ui": list(message.a2ui or []) or legacy_ui_to_a2ui(message.ui),
        "tools": list(message.tools or []),
        "createdAt": message.created_at.isoformat() if message.created_at else None,
    }


async def _auto_title(text: str) -> str:
    try:
        model = get_grader_model()
        response = await model.ainvoke(
            [{"role": "user", "content": TITLE_PROMPT.format(message=text[:500])}]
        )
        cleaned = visible_assistant_text(response.content).strip().strip('"')[:80]
        return cleaned or (text or "New chat")[:60]
    except Exception:  # noqa: BLE001
        return (text or "New chat")[:60]


async def _ensure_thread_title(
    session: AsyncSession, thread: ChatThread, text: str
) -> None:
    """Replace the placeholder title and flush so list views see it immediately."""
    if thread.title and thread.title.strip() and thread.title.strip() != "New chat":
        return
    thread.title = await _auto_title(text)
    thread.updated_at = utcnow()
    await session.flush()


class LessonTutorService:
    """Start a lesson-scoped tutor thread (lesson-engine contract)."""

    def __init__(
        self,
        session: AsyncSession,
        user_id: str,
        lesson_id: str,
        body: TutorThreadCreateIn,
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.lesson_id = lesson_id
        self.body = body

    async def process(self) -> dict:
        from sqlalchemy import select

        from app.database.models import Lesson, Subtopic, Topic

        row = (
            await self.session.execute(
                select(Lesson.id, Topic.id, Topic.subject_id)
                .join(Subtopic, Subtopic.id == Lesson.subtopic_id)
                .join(Topic, Topic.id == Subtopic.topic_id)
                .where(Lesson.id == self.lesson_id)
            )
        ).one_or_none()
        if row is None:
            raise ApiError(404, "Lesson not found")
        _, topic_id, subject_id = row
        payload = self.body.model_copy(
            update={
                "lessonId": self.lesson_id,
                "topicId": self.body.topicId or topic_id,
                "subjectId": self.body.subjectId or subject_id,
            }
        )
        return await CreateTutorThreadService(
            self.session, self.user_id, payload
        ).process()


class CreateTutorThreadService:
    def __init__(
        self,
        session: AsyncSession,
        user_id: str,
        body: TutorThreadCreateIn,
        tier: str = "FREEMIUM",
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.body = body
        self.tier = tier

    async def process(self) -> dict:
        require_rag()
        question = await self._validate_refs()
        title = self.body.title
        first = (self.body.firstMessage or "").strip()
        wrong = (self.body.wrongAnswerContext or "").strip()
        if first:
            await enforce_tutor_quota(self.session, self.user_id, self.tier)
        if not title and first:
            title = await _auto_title(first)
        thread = ChatThread(
            id=cuid(),
            user_id=self.user_id,
            title=title or "New chat",
            subject_id=self.body.subjectId,
            topic_id=self.body.topicId,
            question_id=self.body.questionId,
            lesson_id=self.body.lessonId,
            exam_type=question.exam_type if question else None,
            exam_year=question.exam_year if question else None,
        )
        await chat_threads_repository.add(self.session, thread, flush=True)

        if wrong and self.body.questionId:
            system = ChatMessage(
                id=cuid(),
                thread_id=thread.id,
                role="system",
                content=(
                    "The student answered a practice question incorrectly. "
                    f"Their answer was: {wrong}. Help them understand the mistake "
                    "without simply restating the answer key unless they ask."
                ),
            )
            await chat_messages_repository.add(self.session, system, flush=True)

        assistant_payload = None
        if first:
            user_msg = ChatMessage(
                id=cuid(),
                thread_id=thread.id,
                role="user",
                content=first,
            )
            await chat_messages_repository.add(self.session, user_msg, flush=True)
            assistant_payload = await _run_graph_and_persist(
                self.session, thread, user_msg, self.body.context
            )

        messages = await chat_messages_repository.for_thread(self.session, thread.id)
        out = _thread_out(thread, messages)
        if assistant_payload:
            out["assistantMessage"] = assistant_payload
        if first:
            capture(
                self.user_id,
                "tutor_message_sent",
                {"surface": "lesson" if thread.lesson_id else "tutor"},
            )
        return out

    async def _validate_refs(self):
        """Validate all referenced IDs and return the Question if one was provided."""
        if self.body.topicId:
            topic = await topics_repository.by_id(self.session, self.body.topicId)
            if topic is None:
                raise ApiError(400, "Unknown topic")
            if self.body.subjectId and topic.subject_id != self.body.subjectId:
                raise ApiError(400, "Topic does not belong to that subject")
        question = None
        if self.body.questionId:
            question = await questions_repository.by_id(
                self.session, self.body.questionId
            )
            if question is None:
                raise ApiError(400, "Unknown question")
        if self.body.lessonId:
            lesson = await lessons_repository.by_id(self.session, self.body.lessonId)
            if lesson is None:
                raise ApiError(400, "Unknown lesson")
        return question


class ListTutorThreadsService:
    def __init__(self, session: AsyncSession, user_id: str) -> None:
        self.session = session
        self.user_id = user_id

    async def process(self) -> dict:
        require_rag()
        rows = await chat_threads_repository.for_user(
            self.session, self.user_id, only_started=True
        )
        return {"threads": [_thread_out(row) for row in rows]}


class GetTutorThreadService:
    def __init__(self, session: AsyncSession, user_id: str, thread_id: str) -> None:
        self.session = session
        self.user_id = user_id
        self.thread_id = thread_id

    async def process(self) -> dict:
        require_rag()
        thread = await _owned_thread(self.session, self.user_id, self.thread_id)
        if await _materialise_stale_run(self.session, thread):
            await self.session.flush()
        messages = await chat_messages_repository.for_thread(self.session, thread.id)
        return _thread_out(thread, messages)


class ListTutorMessagesService:
    def __init__(
        self,
        session: AsyncSession,
        user_id: str,
        thread_id: str,
        *,
        order_by: str = "asc",
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.thread_id = thread_id
        self.order_by = order_by if order_by in {"asc", "desc"} else "asc"

    async def process(self):
        require_rag()
        thread = await _owned_thread(self.session, self.user_id, self.thread_id)
        if self.order_by == "desc":
            ordering = (ChatMessage.created_at.desc(), ChatMessage.id.desc())
        else:
            ordering = (ChatMessage.created_at.asc(), ChatMessage.id.asc())
        query = (
            select(ChatMessage)
            .where(ChatMessage.thread_id == thread.id)
            .order_by(*ordering)
        )
        return await apaginate(
            self.session,
            query,
            transformer=lambda rows: [_message_out(message) for message in rows],
        )


class DeleteTutorThreadService:
    def __init__(self, session: AsyncSession, user_id: str, thread_id: str) -> None:
        self.session = session
        self.user_id = user_id
        self.thread_id = thread_id

    async def process(self) -> dict:
        require_rag()
        thread = await _owned_thread(self.session, self.user_id, self.thread_id)
        thread.archived = True
        thread.updated_at = utcnow()
        await self.session.flush()
        return {"ok": True}


class PostTutorMessageService:
    def __init__(
        self,
        session: AsyncSession,
        user_id: str,
        thread_id: str,
        body: TutorMessageIn,
        tier: str = "FREEMIUM",
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.thread_id = thread_id
        self.body = body
        self.tier = tier

    async def process(self) -> dict:
        require_rag()
        await enforce_tutor_quota(self.session, self.user_id, self.tier)
        thread = await _owned_thread(self.session, self.user_id, self.thread_id)
        content = self.body.content.strip()
        if not content:
            raise ApiError(400, "content is required")
        user_msg = ChatMessage(
            id=cuid(),
            thread_id=thread.id,
            role="user",
            content=content,
        )
        async with held_thread(self.session, hub, ChatThread, thread.id):
            await chat_messages_repository.add(self.session, user_msg, flush=True)
            assistant = await _run_graph_and_persist(
                self.session, thread, user_msg, self.body.context
            )
            await _ensure_thread_title(self.session, thread, content)
        capture(
            self.user_id,
            "tutor_message_sent",
            {"surface": "lesson" if thread.lesson_id else "tutor"},
        )
        return {
            "userMessage": _message_out(user_msg),
            "assistantMessage": assistant,
        }


class TutorFeedbackService:
    def __init__(
        self,
        session: AsyncSession,
        user_id: str,
        message_id: str,
        body: TutorFeedbackIn,
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.message_id = message_id
        self.body = body

    async def process(self) -> dict:
        message = await chat_messages_repository.by_id(self.session, self.message_id)
        if message is None:
            raise ApiError(404, "Message not found")
        thread = await chat_threads_repository.by_id(self.session, message.thread_id)
        if thread is None or thread.user_id != self.user_id:
            raise ApiError(404, "Message not found")
        row = ChatFeedback(
            id=cuid(),
            message_id=message.id,
            user_id=self.user_id,
            rating=self.body.rating,
            comment=self.body.comment,
        )
        await chat_feedback_repository.add(self.session, row, flush=True)
        if settings.langsmith_tracing and settings.langsmith_api_key:
            # Best-effort: local row is source of truth; LangSmith is optional.
            pass
        return {"ok": True, "id": row.id}


async def _owned_thread(
    session: AsyncSession, user_id: str, thread_id: str
) -> ChatThread:
    thread = await chat_threads_repository.by_id(session, thread_id)
    if thread is None or thread.user_id != user_id or thread.archived:
        raise ApiError(404, "Thread not found")
    return thread


owned_thread = _owned_thread


def _graph_config(thread: ChatThread) -> RunnableConfig:
    return {
        "configurable": {"thread_id": thread.id, "user_id": thread.user_id},
        "recursion_limit": RECURSION_LIMIT,
    }


def _graph_input(
    thread: ChatThread, messages: list, question: str, scope: dict | None = None
) -> TutorState:
    state: TutorState = {
        "messages": messages,
        "history_version": HISTORY_VERSION,
        "question": question,
        "documents": [],
        "citations": [],
        "rewrite_count": 0,
        "subject_id": thread.subject_id,
        "topic_id": thread.topic_id,
        "question_id": thread.question_id,
        "lesson_id": thread.lesson_id,
        "user_id": thread.user_id,
        "route": None,
        "sql_result": "",
        "decision_trace": [],
        "decision_meta": {},
        "skip_rewrite": False,
        "document_scores": [],
        "pending_action": None,
        "action_decision": None,
        "action_result": None,
        "unverified": [],
    }
    return cast(TutorState, {**state, **(scope or {})})


def _interrupt_value(snapshot: Any) -> dict | None:
    interrupts = getattr(snapshot, "interrupts", None) or ()
    if not interrupts:
        return None
    value = getattr(interrupts[0], "value", None)
    return value if isinstance(value, dict) else None


def _checkpoint_id(snapshot: Any) -> str | None:
    config = getattr(snapshot, "config", None) or {}
    configurable = config.get("configurable") or {}
    checkpoint_id = configurable.get("checkpoint_id")
    return str(checkpoint_id) if checkpoint_id else None


def _proposal_payload(pending: dict, checkpoint_id: str | None) -> dict:
    return public_proposal(pending, checkpoint_id)


def _settled_grounding(
    grounded_on: list | None, action_id: str, status: str
) -> list | None:
    """Drop pending ``actionProposal`` kind so reloads do not redraw the card.

    The summary stays on the message. The matching grounding entry keeps its
    fields, loses ``kind``, and records ``status`` as ``executed`` or ``rejected``.
    """
    if not isinstance(grounded_on, list):
        return None
    changed = False
    settled: list = []
    for item in grounded_on:
        if not isinstance(item, dict) or item.get("kind") != "actionProposal":
            settled.append(item)
            continue
        if item.get("status") not in (None, "pending"):
            settled.append(item)
            continue
        if action_id and item.get("actionId") not in (None, action_id):
            settled.append(item)
            continue
        updated = {key: value for key, value in item.items() if key != "kind"}
        updated["status"] = status
        settled.append(updated)
        changed = True
    return settled if changed else None


async def _settle_proposal_message(
    session: AsyncSession, thread_id: str, action_id: str, status: str
) -> ChatMessage | None:
    rows = await chat_messages_repository.for_thread(session, thread_id)
    for message in reversed(rows):
        grounded = _settled_grounding(message.grounded_on, action_id, status)
        if grounded is None:
            continue
        message.grounded_on = grounded
        return message
    return None


async def _assert_no_pending(graph: Any, config: RunnableConfig) -> dict:
    """The thread's current graph state, refused while an action waits."""
    snapshot = await graph.aget_state(config)
    if _interrupt_value(snapshot):
        raise ApiError(
            409,
            "Approve or dismiss the pending action before sending another message",
        )
    return snapshot.values or {}


@record_call("tutor", "message")
async def _run_graph_and_persist(
    session: AsyncSession,
    thread: ChatThread,
    question: ChatMessage,
    context: AstraPageIn | None = None,
) -> dict:
    user_text = question.content
    input_decision = await guard_input(user_text, audience="student")
    if input_decision.action != "pass":
        current_record().finish("blocked")
        content = canned_reply(input_decision.action, "student")
        assistant = ChatMessage(
            id=cuid(),
            thread_id=thread.id,
            role="assistant",
            content=content,
            grounded_on=[],
        )
        await chat_messages_repository.add(session, assistant, flush=True)
        thread.updated_at = utcnow()
        await session.flush()
        return _message_out(assistant)

    # A quiz made by a tool belongs to this chat, which must exist by then.
    await session.commit()
    history = await chat_messages_repository.for_thread(session, thread.id)
    checkpointer = get_checkpointer()
    graph = get_tutor_graph(checkpointer=checkpointer)
    config = _graph_config(thread)
    tools_for = await tool_context(load_tool_context, thread.user_id, thread.id)
    token = set_tool_context(tools_for)
    pending: dict | None = None
    proposal: dict | None = None
    try:
        values = await _assert_no_pending(graph, config)
        page, scope = await tutor_page(tools_for, thread, context)
        try:
            async with asyncio.timeout(settings.astra_run_timeout_seconds):
                result = await graph.ainvoke(
                    _graph_input(
                        thread,
                        turn_messages(values, history, question.id, page),
                        user_text,
                        scope,
                    ),
                    config=with_tutor_trace(config, thread, kind="message"),
                )
        except TimeoutError as exc:
            current_record().fail(exc)
            raise ApiError(
                504, "That took too long, so Astra stopped.", code="TIMEOUT"
            ) from exc
        snapshot = await graph.aget_state(config)
        pending = _interrupt_value(snapshot)
        if pending:
            current_record().finish("paused")
            proposal = _proposal_payload(pending, _checkpoint_id(snapshot))
            assistant = ChatMessage(
                id=cuid(),
                thread_id=thread.id,
                role="assistant",
                content=str(proposal["summary"]),
                grounded_on=[proposal],
                a2ui=(
                    proposal_surface(proposal) if settings.ai_tutor_a2ui_enabled else []
                )
                or None,
            )
        else:
            reply_msg = result["messages"][-1]
            content = strip_a2ui(
                visible_assistant_text(getattr(reply_msg, "content", ""))
            )
            out_decision = await guard_output(content, audience="student")
            content = apply_output_guard(content, out_decision, audience="student")
            if out_decision.action != "pass":
                await replace_last_answer(graph, config, content)
            assistant = ChatMessage(
                id=cuid(),
                thread_id=thread.id,
                role="assistant",
                content=content,
                grounded_on=(
                    []
                    if out_decision.action != "pass"
                    else [*(result.get("citations") or []), *figure_notice(result)]
                ),
            )
    finally:
        reset_tool_context(token)
        await tools_for.session.close()
    await chat_messages_repository.add(session, assistant, flush=True)
    thread.updated_at = utcnow()
    await session.flush()
    payload = _message_out(assistant)
    if pending and proposal:
        payload["paused"] = True
        payload["pendingAction"] = proposal
    return payload


def _reject_if_running(thread: ChatThread) -> None:
    if is_busy(hub, thread.id, thread.active_run):
        raise run_active()


async def _commit_assistant(
    session: AsyncSession,
    thread: ChatThread,
    *,
    content: str,
    grounded_on: list | None,
    tools: list | None = None,
    a2ui: list | None = None,
    on_block: Callable[[str], Awaitable[None]] | None = None,
) -> dict:
    """Screen and save a reply. ``on_block`` gets the safe text that replaced it."""
    visible = strip_a2ui(content)
    out_decision = await guard_output(visible, audience="student")
    if out_decision.action != "pass":
        visible = apply_output_guard(visible, out_decision, audience="student")
        grounded_on = []
        a2ui = None
        if on_block is not None:
            await on_block(visible)
    visible = reply_or_apology(visible, bool(a2ui))
    assistant = ChatMessage(
        id=cuid(),
        thread_id=thread.id,
        role="assistant",
        content=visible,
        grounded_on=grounded_on or [],
        tools=list(tools) if tools else None,
        a2ui=list(a2ui) if a2ui else None,
    )
    await chat_messages_repository.add(session, assistant, flush=True)
    thread.updated_at = utcnow()
    await session.commit()
    return _message_out(assistant)


async def _materialise_stale_run(session: AsyncSession, thread: ChatThread) -> bool:
    """Store whatever a dead run already showed, then clear ``activeRun``."""
    if not should_clear_stored_run(thread):
        return False
    frames = thread.run_events if isinstance(thread.run_events, list) else []
    content, tools = partial_from_events(frames)
    surface = a2ui_from_events(frames)
    messages = await chat_messages_repository.for_thread(session, thread.id)
    last_user = -1
    for index, message in enumerate(messages):
        if message.role == "user":
            last_user = index
    already = any(message.role == "assistant" for message in messages[last_user + 1 :])
    if not already and (content or surface):
        await chat_messages_repository.add(
            session,
            ChatMessage(
                id=cuid(),
                thread_id=thread.id,
                role="assistant",
                content=content,
                grounded_on=[],
                tools=tools or None,
                a2ui=surface or None,
            ),
            flush=True,
        )
    thread.active_run = None
    thread.run_events = None
    thread.updated_at = utcnow()
    return True


async def _finish_paused_run(thread: ChatThread) -> None:
    """Resume settled the card, so the paused run is no longer rejoinable."""
    live = hub.for_thread(thread.id)
    if live is not None and live.status == "paused":
        live.status = "finished"
        await live.seal()
        hub.drop(live)
    thread.active_run = None
    thread.run_events = None


async def _beat_loop(thread_id: str, run: TutorRun) -> None:
    await beat_loop(thread_id, run, table="ChatThread", label="tutor")


def _spawn(run: TutorRun, coro: Any) -> TutorRun:
    return spawn_run(run, coro, label="tutor")


async def stop_tutor_stream(
    session: AsyncSession,
    user_id: str,
    thread_id: str,
    *,
    stream_id: str | None = None,
) -> dict:
    """Signal the active SSE stream for this thread to stop.

    Closing the socket does not stop the run. This endpoint does.
    """
    require_rag()
    thread = await _owned_thread(session, user_id, thread_id)
    result = await asyncio.to_thread(request_stop, thread.id, stream_id)
    stored = thread.active_run if isinstance(thread.active_run, dict) else None
    live = hub.for_thread(thread.id)
    matches = stream_id is None or (stored or {}).get("runId") == stream_id
    if live is None and matches and should_clear_stored_run(thread):
        await _materialise_stale_run(session, thread)
    return result


async def start_message_run(
    session: AsyncSession,
    user_id: str,
    thread_id: str,
    content: str,
    tier: str = "FREEMIUM",
    context: AstraPageIn | None = None,
) -> TutorRun:
    """Validate the turn, then keep running after this request ends."""
    require_rag()
    await enforce_tutor_quota(session, user_id, tier)
    text_value = content.strip()
    if not text_value:
        raise ApiError(400, "content is required")
    thread = await _owned_thread(session, user_id, thread_id)
    _reject_if_running(thread)
    existing = get_tutor_graph(checkpointer=get_checkpointer())
    await _assert_no_pending(existing, _graph_config(thread))
    run_id = cuid()
    await claim_thread(hub, ChatThread, thread.id, run_id)
    run = hub.create(user_id, thread.id, run_id)
    return _spawn(
        run, _produce_tutor_run(run, user_id, thread.id, text_value, context=context)
    )


async def start_new_thread_run(
    body: TutorThreadCreateIn,
    user_id: str,
    *,
    existing_thread_id: str | None = None,
) -> TutorRun:
    """Spawn a background run for a new (or resumed) thread stream.

    When ``existing_thread_id`` is provided the run attaches to that thread
    immediately instead of creating a fresh one inside the background task.
    """
    run_id = cuid()
    if existing_thread_id is not None:
        await claim_thread(hub, ChatThread, existing_thread_id, run_id)
    run = hub.create(user_id, existing_thread_id, run_id)
    return _spawn(
        run,
        _produce_tutor_run(
            run,
            user_id,
            existing_thread_id,
            body.firstMessage or "",
            create=body if existing_thread_id is None else None,
            context=body.context,
        ),
    )


async def prepare_new_thread_stream(
    session: AsyncSession,
    user_id: str,
    body: TutorThreadCreateIn,
    tier: str = "FREEMIUM",
) -> tuple[TutorThreadCreateIn, str | None]:
    """Validate a create-and-stream request before the response starts.

    Returns ``(body, existing_thread_id)``.  When the student already has an
    open thread for the same question the caller should resume that thread
    rather than creating a new one; ``existing_thread_id`` will be non-None in
    that case.  Nothing is written to the database here — the thread is created
    (or the existing one reused) by the background task that handles the stream.
    """
    require_rag()
    if not (body.firstMessage or "").strip():
        raise ApiError(400, "firstMessage is required")
    await enforce_tutor_quota(session, user_id, tier)
    if body.lessonId:
        from app.database.models import Lesson, Subtopic, Topic

        row = (
            await session.execute(
                select(Topic.id, Topic.subject_id)
                .select_from(Lesson)
                .join(Subtopic, Subtopic.id == Lesson.subtopic_id)
                .join(Topic, Topic.id == Subtopic.topic_id)
                .where(Lesson.id == body.lessonId)
            )
        ).one_or_none()
        if row is None:
            raise ApiError(404, "Lesson not found")
        body = body.model_copy(
            update={
                "topicId": body.topicId or row[0],
                "subjectId": body.subjectId or row[1],
            }
        )
    await CreateTutorThreadService(session, user_id, body)._validate_refs()

    # Check whether the student already has a thread for this question so the
    # stream can resume it instead of creating a duplicate.
    existing_thread_id: str | None = None
    if body.questionId:
        existing = await chat_threads_repository.for_user_question(
            session, user_id, body.questionId
        )
        if existing is not None:
            _reject_if_running(existing)
            existing_thread_id = existing.id

    return body, existing_thread_id


@record_stream("tutor")
async def _produce_tutor_run(
    run: TutorRun,
    user_id: str,
    thread_id: str | None,
    content: str,
    *,
    create: TutorThreadCreateIn | None = None,
    context: AstraPageIn | None = None,
) -> None:
    """Run the graph on its own task. Disconnect does not cancel it."""
    tools = ToolTracker()
    a2ui_turn = A2uiTurn() if settings.ai_tutor_a2ui_enabled else None
    surfaces = SurfaceCollector()
    heartbeat: asyncio.Task | None = None
    watcher: asyncio.Task | None = None
    titles: TitleWriter | None = None
    log: RunLog | None = None
    thread: ChatThread | None = None
    begun = False
    final_text_parts: list[str] = []
    citations: list = []
    async with async_session() as session:

        async def emit(event: str, data: dict, *, force: bool = False) -> None:
            if event == "done" and titles is not None:
                title = await titles.finish()
                if title:
                    data = {**data, "threadTitle": title}
            await run.publish(event, data)
            if log is not None:
                await log.note(force=event in KEY_EVENTS)

        async def flush_a2ui() -> None:
            """Finish the A2UI stream: release held text, send last messages."""
            if a2ui_turn is None:
                return
            text, messages = a2ui_turn.close()
            if text:
                await emit("token", {"text": text})
            if messages:
                await emit("a2ui", {"messages": messages}, force=True)

        def a2ui_for(full: str) -> list | None:
            """Surfaces to keep: cards built from tool results, plus the
            model's own UI when its block is in the final text (it is not if
            the output guard replaced the reply)."""
            if a2ui_turn is None:
                return None
            written = a2ui_turn.messages if has_a2ui_markup(full) else []
            return [*surfaces.messages, *written] or None

        async def emit_tool_surface(tool_name: str, output: Any) -> None:
            """Show a card for a finished read tool, built from its real data."""
            if a2ui_turn is None:
                return
            fresh = surfaces.add(surface_for_tool(tool_name, output))
            if fresh:
                await emit("a2ui", {"messages": fresh}, force=True)

        async def emit_closes(phase: str) -> None:
            for payload in tools.close_remaining(phase):
                await emit("tool", payload, force=True)

        try:
            require_rag()
            text_value = content.strip()
            if create is None:
                if thread_id is None:
                    raise ApiError(404, "Thread not found")
                thread = await _owned_thread(session, user_id, thread_id)
            else:
                # Fetch question to snapshot exam context on the new thread.
                q_exam_type: str | None = None
                q_exam_year: int | None = None
                if create.questionId:
                    q = await questions_repository.by_id(session, create.questionId)
                    if q is not None:
                        q_exam_type = q.exam_type
                        q_exam_year = q.exam_year
                thread = ChatThread(
                    id=cuid(),
                    user_id=user_id,
                    title=create.title or "New chat",
                    subject_id=create.subjectId,
                    topic_id=create.topicId,
                    question_id=create.questionId,
                    lesson_id=create.lessonId,
                    exam_type=q_exam_type,
                    exam_year=q_exam_year,
                    active_run=active_run(run.run_id),
                )
                await chat_threads_repository.add(session, thread, flush=True)
                hub.bind(run, thread.id)
                wrong = (create.wrongAnswerContext or "").strip()
                if wrong and create.questionId:
                    await chat_messages_repository.add(
                        session,
                        ChatMessage(
                            id=cuid(),
                            thread_id=thread.id,
                            role="system",
                            content=(
                                "The student answered a practice question "
                                "incorrectly. "
                                f"Their answer was: {wrong}. Help them understand "
                                "the mistake without simply restating the answer "
                                "key unless they ask."
                            ),
                        ),
                        flush=True,
                    )
            if not text_value:
                raise ApiError(400, "content is required")
            user_msg = ChatMessage(
                id=cuid(),
                thread_id=thread.id,
                role="user",
                content=text_value,
            )
            await chat_messages_repository.add(session, user_msg, flush=True)
            await session.commit()
            titles = TitleWriter(ChatThread, thread, text_value, _auto_title)
            capture(
                user_id,
                "tutor_message_sent",
                {"surface": "lesson" if thread.lesson_id else "tutor"},
            )
            log = RunLog(thread.id, run)
            begin_stream(thread.id, run.run_id)
            begun = True
            watcher = asyncio.create_task(watch_for_stop(thread.id, run.run_id))
            heartbeat = asyncio.create_task(_beat_loop(thread.id, run))
            await emit(
                "streamStarted",
                {
                    "streamId": run.run_id,
                    "runId": run.run_id,
                    "threadId": thread.id,
                    "userMessageId": user_msg.id,
                    # Written beside the answer and sent on ``done``.
                    "threadTitle": (
                        None if needs_title(thread.title) else thread.title
                    ),
                },
                force=True,
            )
            user_payload = _message_out(user_msg)
            user_payload["streamId"] = run.run_id
            user_payload["runId"] = run.run_id
            await emit("userMessage", user_payload, force=True)

            input_decision = await guard_input(text_value, audience="student")
            if input_decision.action != "pass":
                current_record().finish("blocked")
                message = await _commit_assistant(
                    session,
                    thread,
                    content=canned_reply(input_decision.action, "student"),
                    grounded_on=[],
                )
                await emit("assistantMessage", message, force=True)
                await emit(
                    "done",
                    {
                        "ok": True,
                        "cancelled": False,
                        "streamId": run.run_id,
                        "runId": run.run_id,
                    },
                    force=True,
                )
                return

            history = await chat_messages_repository.for_thread(session, thread.id)
            checkpointer = get_checkpointer()
            graph = get_tutor_graph(checkpointer=checkpointer)
            config = _graph_config(thread)
            tools_for = await tool_context(load_tool_context, thread.user_id, thread.id)
            events: AsyncGenerator[Any] | None = None
            token = set_tool_context(tools_for)
            cancelled = False
            try:
                values = (await graph.aget_state(config)).values
                page, scope = await tutor_page(tools_for, thread, context)
                events = within(
                    graph.astream_events(
                        _graph_input(
                            thread,
                            turn_messages(values, history, user_msg.id, page),
                            text_value,
                            scope,
                        ),
                        config=with_tutor_trace(config, thread, kind="stream"),
                        version="v2",
                    ),
                    settings.astra_run_timeout_seconds,
                )
                async for event in events:
                    if should_stop(thread.id, run.run_id):
                        cancelled = True
                        break
                    for kind, data in interpret_graph_event(event, tools):
                        await emit(kind, data, force=True)
                    graph_kind = event.get("event")
                    name = event.get("name")
                    node = (event.get("metadata") or {}).get("langgraph_node")
                    if graph_kind == "on_tool_end":
                        await emit_tool_surface(
                            str(name or ""), (event.get("data") or {}).get("output")
                        )
                    if graph_kind == "on_chat_model_stream" and node in _ANSWER_NODES:
                        chunk = event.get("data", {}).get("chunk")
                        piece = None
                        if chunk is not None:
                            piece = getattr(chunk, "content", None)
                        piece_text = visible_assistant_text(piece, strip=False)
                        if piece_text:
                            current_record().first_token()
                            final_text_parts.append(piece_text)
                            shown = piece_text
                            if a2ui_turn is not None:
                                shown, ui_messages = a2ui_turn.feed(piece_text)
                                if ui_messages:
                                    await emit(
                                        "a2ui", {"messages": ui_messages}, force=True
                                    )
                            if shown:
                                await emit("token", {"text": shown})
                    elif graph_kind == "on_chain_end" and name in _FINAL_NODES:
                        output = event.get("data", {}).get("output") or {}
                        citations = output.get("citations") or citations
                        messages = output.get("messages") or []
                        if messages:
                            final = visible_assistant_text(
                                getattr(messages[-1], "content", "")
                            )
                            if final:
                                final_text_parts = [final]
                snapshot = await graph.aget_state(config)
            finally:
                reset_tool_context(token)
                if events is not None:
                    await events.aclose()
                await tools_for.session.close()

            if cancelled or should_stop(thread.id, run.run_id):
                current_record().finish("stopped")
                await emit_closes("failed")
                await flush_a2ui()
                full = "".join(final_text_parts).strip()
                if full:
                    message = await _commit_assistant(
                        session,
                        thread,
                        content=full,
                        grounded_on=citations,
                        tools=tools.snapshot(),
                        a2ui=a2ui_for(full),
                    )
                    await emit("assistantMessage", message, force=True)
                await emit(
                    "done",
                    {
                        "ok": False,
                        "cancelled": True,
                        "streamId": run.run_id,
                        "runId": run.run_id,
                        "userMessageId": user_msg.id,
                    },
                    force=True,
                )
                return

            pending = _interrupt_value(snapshot)
            if pending:
                await emit_closes("done")
                proposal = _proposal_payload(pending, _checkpoint_id(snapshot))
                run.status = "paused"
                current_record().finish("paused")
                assistant = ChatMessage(
                    id=cuid(),
                    thread_id=thread.id,
                    role="assistant",
                    content=str(proposal["summary"]),
                    grounded_on=[proposal],
                    tools=tools.snapshot() or None,
                    a2ui=(
                        [*surfaces.messages, *proposal_surface(proposal)]
                        if a2ui_turn is not None
                        else []
                    )
                    or None,
                )
                await chat_messages_repository.add(session, assistant, flush=True)
                thread.updated_at = utcnow()
                await session.commit()
                await emit("actionProposal", proposal, force=True)
                if assistant.a2ui:
                    await emit(
                        "a2ui", {"messages": proposal_surface(proposal)}, force=True
                    )
                message = _message_out(assistant)
                message["paused"] = True
                message["pendingAction"] = proposal
                await emit("assistantMessage", message, force=True)
                await emit(
                    "done",
                    {
                        "ok": True,
                        "cancelled": False,
                        "paused": True,
                        "streamId": run.run_id,
                        "runId": run.run_id,
                        "pendingAction": proposal,
                    },
                    force=True,
                )
                return

            await emit_closes("done")
            await flush_a2ui()
            full = (
                "".join(final_text_parts).strip()
                or last_answer(snapshot.values.get("messages") or [])
                or "I couldn't put that into a reply."
            )
            message = await _commit_assistant(
                session,
                thread,
                content=full,
                grounded_on=[*citations, *figure_notice(snapshot.values)],
                tools=tools.snapshot(),
                a2ui=a2ui_for(full),
                on_block=partial(replace_last_answer, graph, config),
            )
            await emit("assistantMessage", message, force=True)
            await emit(
                "done",
                {
                    "ok": True,
                    "cancelled": False,
                    "streamId": run.run_id,
                    "runId": run.run_id,
                },
                force=True,
            )
            current_record().finish("completed")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            current_record().fail(exc)
            logger.exception("tutor run failed")
            if thread is not None and final_text_parts:
                with contextlib.suppress(Exception):
                    await _commit_assistant(
                        session,
                        thread,
                        content="".join(final_text_parts).strip(),
                        grounded_on=citations,
                        tools=tools.snapshot(),
                        a2ui=a2ui_for("".join(final_text_parts)),
                    )
            with contextlib.suppress(Exception):
                await emit_closes("failed")
                await emit(
                    "done",
                    {
                        "ok": False,
                        "cancelled": False,
                        "code": failure_code(exc),
                        "streamId": run.run_id,
                        "runId": run.run_id,
                    },
                    force=True,
                )
        finally:
            if titles is not None:
                titles.cancel()
            for helper in (heartbeat, watcher):
                if helper is not None:
                    helper.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await helper
            if run.status != "paused":
                await run.seal()
                run.status = "finished"
                if log is not None:
                    await grace_before_clear()
                    await log.clear()
                elif run.thread_id:
                    await Claim(ChatThread, run.thread_id, run.run_id).release()
                hub.drop(run)
            else:
                await run.seal()
            if begun and thread is not None:
                end_stream(thread.id, run.run_id)


def _synthetic_paused_frames(
    thread: ChatThread, messages: list[ChatMessage]
) -> list[dict]:
    run_id = ""
    stored = thread.active_run if isinstance(thread.active_run, dict) else None
    if stored:
        run_id = str(stored.get("runId") or "")
    for message in reversed(messages):
        for item in message.grounded_on or []:
            if not isinstance(item, dict) or item.get("kind") != "actionProposal":
                continue
            if item.get("status") not in (None, "pending"):
                continue
            proposal = dict(item)
            body = _message_out(message)
            body["paused"] = True
            body["pendingAction"] = proposal
            return [
                {"id": "1", "event": "actionProposal", "data": proposal},
                {"id": "2", "event": "assistantMessage", "data": body},
                {
                    "id": "3",
                    "event": "done",
                    "data": {
                        "ok": True,
                        "cancelled": False,
                        "paused": True,
                        "streamId": run_id,
                        "runId": run_id,
                        "pendingAction": proposal,
                    },
                },
            ]
    return []


async def _iter_frames(frames: list[dict], after: int) -> AsyncIterator[dict]:
    for frame in frames:
        raw = frame.get("id")
        if isinstance(raw, str) and raw.isdigit() and int(raw) > after:
            yield frame


async def _iter_persisted_run(
    thread_id: str, run_id: str, after: int
) -> AsyncIterator[dict]:
    """Poll the thread row when this process is not the one running the graph."""
    cursor = after
    saw_done = False
    while True:
        async with async_session() as session:
            thread = await chat_threads_repository.by_id(session, thread_id)
            if thread is None:
                return
            frames = thread.run_events if isinstance(thread.run_events, list) else []
            stored = thread.active_run if isinstance(thread.active_run, dict) else None
        fresh: list[dict] = []
        for frame in frames:
            if not isinstance(frame, dict):
                continue
            raw = frame.get("id")
            if not isinstance(raw, str) or not raw.isdigit():
                continue
            frame_id = int(raw)
            if frame_id > cursor:
                fresh.append(frame)
                cursor = frame_id
                if frame.get("event") == "done":
                    saw_done = True
        for frame in fresh:
            yield frame
        if saw_done:
            return
        if not stored or stored.get("runId") != run_id:
            return
        if stored.get("status") == "paused":
            return
        if is_stale_run(stored):
            return
        await asyncio.sleep(0.3)


async def open_run_replay(
    session: AsyncSession,
    user_id: str,
    thread_id: str,
    run_id: str,
    last_event_id: str | None,
) -> AsyncIterator[dict]:
    """Replay frames after ``Last-Event-ID``, then follow the live run."""
    thread = await _owned_thread(session, user_id, thread_id)
    run = hub.get(run_id)
    stored = thread.active_run if isinstance(thread.active_run, dict) else None
    # Resume clears the row. A paused buffer on this process is then stale.
    if (
        run is not None
        and run.status == "paused"
        and (stored is None or stored.get("runId") != run.run_id)
    ):
        hub.drop(run)
        run = None
    if (
        run is not None
        and run.user_id == user_id
        and run.thread_id == thread.id
        and run.status in {"running", "paused"}
    ):
        return run.iter_after(replay_cursor(last_event_id, run.events))
    if not stored or stored.get("runId") != run_id:
        raise ApiError(404, "Run not found")
    if stored.get("status") not in {"running", "paused", "finished"}:
        raise ApiError(404, "Run not found")
    if stored.get("status") == "running" and is_stale_run(stored):
        raise ApiError(404, "Run not found")
    frames = thread.run_events if isinstance(thread.run_events, list) else []
    if stored.get("status") == "paused" and not frames:
        messages = await chat_messages_repository.for_thread(session, thread.id)
        frames = _synthetic_paused_frames(thread, messages)
        if not frames:
            raise ApiError(404, "Run not found")
        return _iter_frames(frames, replay_cursor(last_event_id, frames))
    return _iter_persisted_run(thread.id, run_id, replay_cursor(last_event_id, frames))


def _outcome_text(result: dict) -> str:
    messages = result.get("messages") or []
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return visible_assistant_text(getattr(message, "content", ""))
    return ""


async def validate_resume(
    session: AsyncSession, user_id: str, thread_id: str, body: TutorActionResumeIn
) -> None:
    """Reject a bad resume with a normal HTTP error, before any SSE bytes go out.

    Once a streaming response has started, an error cannot change its status; it
    would only cut the stream. The checks are the same ones ``_resume_graph``
    makes, so a request that passes here fails there only for a real graph error.
    """
    thread = await _owned_thread(session, user_id, thread_id)
    _reject_if_running(thread)
    graph = get_tutor_graph(checkpointer=get_checkpointer())
    pending = _interrupt_value(await graph.aget_state(_graph_config(thread)))
    if pending is None:
        raise ApiError(409, "No action waiting for approval")
    if body.actionId and pending.get("actionId") != body.actionId:
        raise ApiError(409, "That action is no longer pending")
    resume_command(pending, body.approved, body.args)


@record_call("tutor", "resume")
async def _resume_graph(
    session: AsyncSession, thread: ChatThread, body: TutorActionResumeIn
) -> tuple[dict | None, dict | None, dict | None]:
    """Run the decision. The first item is the follow-up message, or None when
    the approval card itself shows the outcome (then no message is added)."""
    graph = get_tutor_graph(checkpointer=get_checkpointer())
    config = _graph_config(thread)
    snapshot = await graph.aget_state(config)
    pending = _interrupt_value(snapshot)
    if pending is None:
        raise ApiError(409, "No action waiting for approval")
    if body.actionId and pending.get("actionId") != body.actionId:
        raise ApiError(409, "That action is no longer pending")
    payload = resume_command(pending, body.approved, body.args)
    token = set_tool_context(
        await load_tool_context(session, thread.user_id, thread.id)
    )
    try:
        result = await graph.ainvoke(
            Command(resume=payload),
            config=with_tutor_trace(config, thread, kind="resume"),
        )
    finally:
        reset_tool_context(token)
    text = _outcome_text(result) or (
        "Done." if body.approved else "Okay — I won't make that change."
    )
    status = "executed" if body.approved else "rejected"
    action_id = str(pending.get("actionId") or body.actionId or "")
    settled = await _settle_proposal_message(session, thread.id, action_id, status)
    await _finish_paused_run(thread)
    action_result = result.get("action_result")
    if not isinstance(action_result, dict):
        action_result = None
    # When the approval card is a surface, update it in place with the outcome
    # (done, dismissed or failed) instead of adding a message below it.
    update = (
        proposal_outcome(
            list(settled.a2ui or []),
            approved=body.approved,
            result=action_result,
            tool=str(pending.get("tool") or ""),
        )
        if settled is not None
        else []
    )
    assistant_out: dict | None = None
    if settled is not None and update:
        settled.a2ui = [*(settled.a2ui or []), *update]
        # Keep the outcome in the history the model sees on the next turn.
        settled.content = f"{settled.content}\n\n{text}".strip()
    else:
        assistant = ChatMessage(
            id=cuid(),
            thread_id=thread.id,
            role="assistant",
            content=text,
            grounded_on=[],
        )
        await chat_messages_repository.add(session, assistant, flush=True)
        assistant_out = _message_out(assistant)
    thread.updated_at = utcnow()
    await session.flush()
    return (
        assistant_out,
        action_result,
        (_message_out(settled) if settled is not None else None),
    )


async def resume_tutor_action(
    session: AsyncSession, user_id: str, thread_id: str, body: TutorActionResumeIn
) -> dict:
    """Approve or reject a paused study-plan proposal. Does not spend a message."""
    require_rag()
    thread = await _owned_thread(session, user_id, thread_id)
    async with held_thread(session, hub, ChatThread, thread.id):
        message, action_result, proposal_message = await _resume_graph(
            session, thread, body
        )
    return {
        "ok": True,
        "approved": body.approved,
        "assistantMessage": message,
        "proposalMessage": proposal_message,
        "actionResult": action_result,
    }


async def stream_resume_tutor_action(
    user_id: str, thread_id: str, body: TutorActionResumeIn
) -> AsyncIterator[dict]:
    async def decide() -> tuple[dict | None, dict | None, dict | None]:
        async with async_session() as session:
            require_rag()
            thread = await _owned_thread(session, user_id, thread_id)
            async with held_thread(session, hub, ChatThread, thread.id):
                return await _resume_graph(session, thread, body)

    try:
        message, action_result, proposal_message = await finish_regardless(decide())
    except Exception as exc:
        # The response has started, so a refusal has to be an event.
        if not isinstance(exc, ApiError):
            logger.exception("astra approval failed")
        yield {
            "event": "done",
            "data": {"ok": False, "cancelled": False, "code": failure_code(exc)},
        }
        return
    event = "actionExecuted" if body.approved else "actionRejected"
    yield {
        "event": event,
        "data": {
            **(action_result or {"approved": body.approved}),
            "proposalMessage": proposal_message,
        },
    }
    if proposal_message is not None:
        yield {"event": "proposalSettled", "data": proposal_message}
    if message is not None:
        yield {"event": "assistantMessage", "data": message}
    yield {
        "event": "done",
        "data": {
            "ok": True,
            "cancelled": False,
            "paused": False,
            "approved": body.approved,
        },
    }
