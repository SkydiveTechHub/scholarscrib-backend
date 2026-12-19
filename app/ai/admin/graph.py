"""Admin Astra graph. Tools, prompts, and permissions stay out of the student tutor."""

from __future__ import annotations

from typing import Annotated, Any, Literal, cast

from langchain_core.messages import AIMessage, BaseMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from app.ai.admin.context import get_admin_tool_context
from app.ai.admin.execute import execute_admin_action
from app.ai.admin.prompts import (
    ACTION_SYSTEM,
    CHITCHAT_SYSTEM,
    CLASSIFY_PROMPT,
    DOMAIN_PROMPT,
)
from app.ai.admin.tools import ensure_admin_tools, tools_for
from app.ai.admin.tools.registry import DOMAINS, capability_catalog
from app.ai.core.action import (
    action_history,
    await_action_approval,
    capabilities_prompt,
    inspect_action_tools,
    load_tools,
    route_after_action_agent,
    route_after_approval,
    route_after_inspect,
    run_tools_with_loading,
)
from app.ai.core.genui.guidance import TOOL_CARDS_GUIDANCE
from app.ai.core.guardrails import (
    apply_output_guard,
    guard_output,
)
from app.ai.core.llm import get_chat_model, get_grader_model
from app.ai.core.message_text import visible_assistant_text
from app.core.config import settings
from app.core.logger import logger

RECURSION_LIMIT = 40

_GREETINGS = frozenset(
    {
        "hi",
        "hello",
        "hey",
        "thanks",
        "thank you",
        "good morning",
        "good afternoon",
        "good evening",
    }
)

_DOMAIN_WORDS: dict[str, tuple[str, ...]] = {
    "students": ("student", "suspend", "sign out", "sign-out", "freemium"),
    "questions": ("question", "past paper", "coverage"),
    "lessons": ("lesson", "markdown"),
    "materials": ("material", "resource"),
    "announcements": ("announcement", "broadcast", "notify"),
    "terms": ("academic term", "term dates"),
    "catalogue": ("curriculum", "subject", "topic"),
    "dashboard": ("dashboard", "overview", "analytics", "stats", "how many"),
    "audit": ("audit",),
    "provider": ("backfill", "provider", "aloc"),
    "rag": ("reindex", "search index", "index job"),
    "team": (
        "create admin",
        "new admin",
        "deactivate admin",
        "admin team",
        "other admin",
        "admins",
    ),
}


class AdminAstraState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    question: str
    route: str | None
    domains: list[str]
    decision_meta: dict[str, Any]
    pending_action: dict[str, Any] | None
    action_decision: dict[str, Any] | None
    action_result: dict[str, Any] | None


class RouteDecision(BaseModel):
    route: Literal["chitchat", "work"]


class DomainDecision(BaseModel):
    domains: list[str] = Field(min_length=1, max_length=2)


def _normalise(text: str) -> str:
    cleaned = text.lower()
    for mark in "?!.,":
        cleaned = cleaned.replace(mark, " ")
    return " ".join(cleaned.split())


def pick_domains(question: str) -> list[str]:
    """Up to two domains. Empty when the wording is not specific."""
    text = _normalise(question)
    scored: list[tuple[int, str]] = []
    for domain, words in _DOMAIN_WORDS.items():
        score = sum(1 for word in words if word in text)
        if score:
            scored.append((score, domain))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [domain for _, domain in scored[:2]]


def classify_route(question: str) -> str | None:
    """``chitchat``, ``work``, or None when a model should decide."""
    text = _normalise(question)
    if text in _GREETINGS or text.startswith("hi ") or text.startswith("hello "):
        return "chitchat"
    if pick_domains(question):
        return "work"
    return None


def route_after_classify(state: AdminAstraState) -> str:
    if state.get("route") == "chitchat":
        return "chitchat"
    return "pick_domain"


def _known_domains(names: list[str]) -> list[str]:
    picked = [name for name in names if name in DOMAINS]
    return picked[:2]


def _llm_route(question: str) -> str:
    try:
        prompt = CLASSIFY_PROMPT.format(question=question)
        result = (
            get_grader_model()
            .with_structured_output(RouteDecision)
            .invoke([{"role": "user", "content": prompt}])
        )
        if isinstance(result, RouteDecision):
            route = result.route
        else:
            route = getattr(result, "route", "work")
    except Exception:
        logger.exception("admin astra classify failed")
        return "work"
    return route if route in {"chitchat", "work"} else "work"


def _llm_domains(question: str) -> list[str]:
    prompt = DOMAIN_PROMPT.format(domains=", ".join(DOMAINS), question=question)
    try:
        result = (
            get_grader_model()
            .with_structured_output(DomainDecision)
            .invoke([{"role": "user", "content": prompt}])
        )
        if isinstance(result, DomainDecision):
            raw = result.domains
        else:
            raw = getattr(result, "domains", [])
    except Exception:
        logger.exception("admin astra domain pick failed")
        return []
    if not isinstance(raw, list):
        return []
    return _known_domains([str(item) for item in raw])


async def classify_intent_node(state: AdminAstraState) -> dict[str, Any]:
    question = state.get("question") or ""
    route = classify_route(question)
    source = "heuristic"
    if route is None:
        route = _llm_route(question)
        source = "model"
    meta = {
        "node": "classify_intent",
        "route": route,
        "source": source,
        "confidence": 1.0 if source == "heuristic" else 0.6,
    }
    return {"question": question, "route": route, "decision_meta": meta}


async def pick_domain_node(state: AdminAstraState) -> dict[str, Any]:
    question = state.get("question") or ""
    domains = pick_domains(question)
    source = "heuristic"
    if not domains:
        domains = _llm_domains(question)
        source = "model"
    if not domains:
        domains = ["dashboard"]
        source = "fallback"
    meta = {
        "node": "pick_domain",
        "route": ",".join(domains),
        "source": source,
        "confidence": 1.0 if source == "heuristic" else 0.6,
    }
    return {"domains": domains, "decision_meta": meta}


async def chitchat_node(state: AdminAstraState) -> dict[str, Any]:
    history = action_history(state.get("messages") or [])
    response = get_chat_model().invoke(
        [SystemMessage(content=CHITCHAT_SYSTEM), *history]
    )
    text = visible_assistant_text(getattr(response, "content", ""))
    decision = await guard_output(text, audience="admin")
    if decision.action != "pass":
        response = AIMessage(
            content=apply_output_guard(text, decision, audience="admin")
        )
    return {"messages": [response]}


def _action_prompt(domains: str, *, is_owner: bool = False) -> str:
    text = ACTION_SYSTEM.format(domains=domains)
    names = [item.strip() for item in domains.split(",") if item.strip()]
    text += capabilities_prompt(capability_catalog(is_owner=is_owner), names)
    if settings.ai_admin_astra_a2ui_enabled:
        text += TOOL_CARDS_GUIDANCE
    return text


def action_agent_node(state: AdminAstraState) -> dict[str, Any]:
    ensure_admin_tools()
    ctx = get_admin_tool_context()
    bound = tools_for(list(state.get("domains") or []), is_owner=ctx.is_owner)
    if not bound:
        return {
            "messages": [
                AIMessage(content="That area is limited to the owner account.")
            ]
        }
    domains = ", ".join(state.get("domains") or [])
    model = get_chat_model().bind_tools([*bound, load_tools])
    history = action_history(state.get("messages") or [])
    prompt = _action_prompt(domains, is_owner=ctx.is_owner)
    response = model.invoke([SystemMessage(content=prompt), *history])
    return {"messages": [response]}


async def action_tools_node(state: AdminAstraState) -> dict[str, Any]:
    ensure_admin_tools()
    ctx = get_admin_tool_context()
    return await run_tools_with_loading(
        cast(dict[str, Any], state),
        catalog=capability_catalog(is_owner=ctx.is_owner),
        tools_for=lambda domains: tools_for(domains, is_owner=ctx.is_owner),
        audience="admin",
    )


async def execute_action_node(state: AdminAstraState) -> dict[str, Any]:
    pending = state.get("pending_action") or {}
    decision = state.get("action_decision") or {}
    name = pending.get("tool")
    chosen = decision.get("args")
    raw_args = chosen if chosen is not None else pending.get("args")
    args = raw_args if isinstance(raw_args, dict) else {}
    ctx = get_admin_tool_context()
    if not isinstance(name, str) or not name:
        result: dict[str, Any] = {"ok": False, "error": "Missing action", "tool": name}
    else:
        result = await execute_admin_action(ctx, name, args)
    return {"action_result": result, "pending_action": None}


async def action_outcome_node(state: AdminAstraState) -> dict[str, Any]:
    """Speak only after an approval. A normal answer already lives on the agent turn.

    Reads finish in ``action_agent`` and then route here because there is no
    tool call left. Inventing ``Done.`` at that point replaces the reply the
    stream just produced.
    """
    result = state.get("action_result")
    decision = state.get("action_decision") or {}
    text: str | None = None
    if isinstance(result, dict):
        if result.get("ok"):
            text = str(result.get("message") or "Done.")
        else:
            text = str(result.get("error") or "I couldn't complete that.")
    elif decision.get("approved") is False:
        text = "Okay — I won't make that change."
    if text is None:
        return {}
    guard = await guard_output(text, audience="admin")
    text = apply_output_guard(text, guard, audience="admin")
    return {
        "messages": [AIMessage(content=text)],
        "pending_action": None,
        "action_decision": None,
    }


def build_admin_graph(checkpointer=None):
    ensure_admin_tools()
    graph = StateGraph(AdminAstraState)
    graph.add_node("classify_intent", classify_intent_node)
    graph.add_node("chitchat", chitchat_node)
    graph.add_node("pick_domain", pick_domain_node)
    graph.add_node("action_agent", action_agent_node)
    graph.add_node("action_tools", action_tools_node)
    graph.add_node("inspect_action_tools", cast(Any, inspect_action_tools))
    graph.add_node("await_action_approval", cast(Any, await_action_approval))
    graph.add_node("execute_action", execute_action_node)
    graph.add_node("action_outcome", action_outcome_node)

    graph.add_edge(START, "classify_intent")
    graph.add_conditional_edges("classify_intent", route_after_classify)
    graph.add_edge("chitchat", END)
    graph.add_edge("pick_domain", "action_agent")
    graph.add_conditional_edges("action_agent", route_after_action_agent)
    graph.add_edge("action_tools", "inspect_action_tools")
    graph.add_conditional_edges("inspect_action_tools", route_after_inspect)
    graph.add_conditional_edges("await_action_approval", route_after_approval)
    graph.add_edge("execute_action", "action_outcome")
    graph.add_edge("action_outcome", END)
    return graph.compile(checkpointer=checkpointer)


def get_admin_graph(checkpointer=None):
    return build_admin_graph(checkpointer=checkpointer)
