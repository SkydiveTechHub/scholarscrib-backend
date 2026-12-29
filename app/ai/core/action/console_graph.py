"""The console graph that admin Astra and center Astra share.

    classify_intent ─┬─ chitchat ────────────────────────────→ END
                     └─ action_agent ⇄ action_tools → inspect_action_tools
                              │              └→ complete_card (⇄ action_tools)
                              │                   └→ await_action_approval
                              │                        └→ execute_action
                              └→ check_figures → action_outcome → compact → END

A product supplies a ``Console``: its prompts, areas, tools and permissions.
Areas stay open for the rest of the chat, so the tools and instructions, which
come first in every request, change as rarely as possible.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired, cast

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from app.ai.core.action.capabilities import (
    Catalog,
    load_tools,
    run_tools_with_loading,
)
from app.ai.core.action.complete import complete_card, route_after_complete
from app.ai.core.action.history import action_history
from app.ai.core.action.nodes import (
    await_action_approval,
    inspector,
    route_after_action_agent,
    route_after_approval,
    route_after_inspect,
)
from app.ai.core.action.steps import run_pending
from app.ai.core.action.tool_calls import ask_with_tools
from app.ai.core.caching import system_message
from app.ai.core.greetings import is_greeting
from app.ai.core.grounding import check_figures
from app.ai.core.guardrails import Audience, apply_output_guard
from app.ai.core.llm import structured_output
from app.ai.core.page import points_at_page, with_page
from app.ai.core.run_record import current_record
from app.ai.core.summary import (
    compact,
    recent_messages,
    router_transcript,
    summary_text,
)
from app.core.logger import logger

MAX_OPEN_AREAS = 3


class ConsoleState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    history_version: int
    question: str
    route: str | None
    # Areas whose tools are open, the most recently asked for last.
    domains: NotRequired[list[str]]
    summary: NotRequired[str]
    summary_from: NotRequired[str | None]
    decision_meta: dict[str, Any]
    pending_action: dict[str, Any] | None
    action_decision: dict[str, Any] | None
    action_result: dict[str, Any] | None
    # Figures in the answer that no lookup accounts for.
    unverified: NotRequired[list[str]]


class ConsoleRoute(BaseModel):
    kind: Literal["chitchat", "work"]
    areas: list[str] = Field(description="The one or two areas needed, if work.")


@dataclass(frozen=True)
class Console:
    """What makes one console Astra different from another."""

    label: str
    audience: Audience
    areas: tuple[str, ...]
    area_words: dict[str, tuple[str, ...]]
    default_area: str
    # Takes {areas}, {open}, {recent} and {question}.
    router_prompt: str
    chitchat_prompt: str
    no_tools_reply: str
    action_prompt: Callable[..., str]
    chat_model: Callable[[], Any]
    grader_model: Callable[[], Any]
    guard_output: Callable[..., Awaitable[Any]]
    ensure_tools: Callable[[], None]
    context: Callable[[], Any]
    tools_for: Callable[..., list[Any]]
    catalog: Callable[..., Catalog]
    execute: Callable[..., Awaitable[dict[str, Any]]]
    # Whether a tool, by name, proposes a change.
    is_change: Callable[[str], bool]


def _normalise(text: str) -> str:
    cleaned = text.lower()
    for mark in "?!.,":
        cleaned = cleaned.replace(mark, " ")
    return " ".join(cleaned.split())


def match_areas(question: str, words: dict[str, tuple[str, ...]]) -> list[str]:
    """Up to two areas. Empty when the wording is not specific."""
    text = _normalise(question)
    scored = [
        (sum(1 for cue in cues if cue in text), area) for area, cues in words.items()
    ]
    scored = sorted((s for s in scored if s[0]), key=lambda s: (-s[0], s[1]))
    return [area for _, area in scored[:2]]


def open_areas(current: list[str], wanted: list[str]) -> list[str]:
    """The areas to have open, the most recently used last.

    Tool definitions are most of what a console request costs, and changing them
    makes the provider read everything again. So nothing closes while the open
    areas are enough. When a new one is needed that cost is paid anyway, and only
    the last area used stays open with it.
    """
    wanted = list(dict.fromkeys(wanted))
    others = [area for area in current if area not in wanted]
    if all(area in current for area in wanted):
        return [*others, *wanted][-MAX_OPEN_AREAS:]
    return [*others[-1:], *wanted]


def route_after_classify(state: ConsoleState) -> str:
    return "chitchat" if state.get("route") == "chitchat" else "action_agent"


async def _ask_router(
    console: Console, state: ConsoleState, question: str
) -> tuple[str, list[str]]:
    """One call, which also reads what was said just before."""
    prompt = console.router_prompt.format(
        areas=", ".join(console.areas),
        open=", ".join(state.get("domains") or []) or "none",
        recent=router_transcript(state.get("messages") or []) or "(none)",
        question=with_page(question, state.get("messages") or []),
    )
    try:
        model = structured_output(console.grader_model(), ConsoleRoute)
        found = await model.ainvoke([{"role": "user", "content": prompt}])
    except Exception:
        logger.exception("%s routing failed", console.label)
        return "work", []
    kind = getattr(found, "kind", "work")
    areas = [a for a in getattr(found, "areas", None) or [] if a in console.areas]
    return kind if kind in ("chitchat", "work") else "work", areas[:2]


async def outcome_update(console: Console, state: ConsoleState) -> dict[str, Any]:
    """Speak only after an approval. A normal answer already lives on the agent
    turn: reads finish in ``action_agent`` and then come here because there is no
    tool call left, and inventing "Done." would replace it."""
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
    guard = await console.guard_output(text, audience=console.audience)
    text = apply_output_guard(text, guard, audience=console.audience)
    return {
        "messages": [AIMessage(content=text)],
        "pending_action": None,
        "action_decision": None,
    }


def build_console_graph(console: Console, checkpointer: Any = None) -> Any:
    console.ensure_tools()

    async def classify_intent(state: ConsoleState) -> dict[str, Any]:
        question = state.get("question") or ""
        current = [a for a in state.get("domains") or [] if a in console.areas]
        route, source = "work", "heuristic"
        areas = match_areas(question, console.area_words)
        if is_greeting(question):
            route, areas = "chitchat", []
        elif not areas or points_at_page(question, state.get("messages") or []):
            route, areas = await _ask_router(console, state, question)
            source = "model"
        opened = open_areas(current, areas)
        if route == "work" and not opened:
            opened, source = [console.default_area], "fallback"
        meta = {
            "node": "classify_intent",
            "route": route,
            "source": source,
            "confidence": 1.0 if source == "heuristic" else 0.6,
        }
        return {
            "question": question,
            "route": route,
            "domains": opened,
            "decision_meta": meta,
        }

    async def chitchat(state: ConsoleState) -> dict[str, Any]:
        model = console.chat_model()
        current_record().note_prompt(console.chitchat_prompt)
        response = await model.ainvoke(
            [
                system_message(model, console.chitchat_prompt, summary_text(state)),
                *action_history(recent_messages(state), limit=None),
            ]
        )
        return {"messages": [response]}

    async def ask(state: ConsoleState, *extra: HumanMessage) -> AIMessage:
        """One turn of the agent; ``extra`` is read once and never stored."""
        console.ensure_tools()
        ctx = console.context()
        # Listed in the registry's order, so the same areas read the same.
        areas = [a for a in console.areas if a in (state.get("domains") or [])]
        bound = console.tools_for(areas, is_owner=ctx.is_owner)
        if not bound:
            return AIMessage(content=console.no_tools_reply)
        model = console.chat_model()
        prompt = console.action_prompt(", ".join(areas), is_owner=ctx.is_owner)
        current_record().note_prompt(prompt)
        return await ask_with_tools(
            model,
            [*bound, load_tools],
            [
                system_message(model, prompt, summary_text(state)),
                *action_history(recent_messages(state), limit=None),
                *extra,
            ],
            said=state.get("messages") or [],
        )

    async def action_agent(state: ConsoleState) -> dict[str, Any]:
        return {"messages": [await ask(state)]}

    async def complete_card_node(state: ConsoleState) -> dict[str, Any]:
        return await complete_card(cast(dict[str, Any], state), cast(Any, ask))

    async def check_figures_node(state: ConsoleState) -> dict[str, Any]:
        areas = [a for a in console.areas if a in (state.get("domains") or [])]
        return await check_figures(
            state,
            console.chat_model,
            tools=lambda: console.tools_for(areas, is_owner=console.context().is_owner),
        )

    async def action_tools(state: ConsoleState) -> dict[str, Any]:
        console.ensure_tools()
        ctx = console.context()
        return await run_tools_with_loading(
            cast(dict[str, Any], state),
            catalog=console.catalog(is_owner=ctx.is_owner),
            tools_for=lambda areas: console.tools_for(areas, is_owner=ctx.is_owner),
            audience=console.audience,
            session=ctx.session,
        )

    async def execute_action(state: ConsoleState) -> dict[str, Any]:
        ctx = console.context()
        result = await run_pending(
            cast(dict[str, Any], state),
            lambda name, args: console.execute(ctx, name, args),
            ctx.session,
        )
        return {"action_result": result, "pending_action": None}

    async def action_outcome(state: ConsoleState) -> dict[str, Any]:
        return await outcome_update(console, state)

    async def compact_node(state: ConsoleState) -> dict[str, Any]:
        return await compact(state, console.grader_model)

    graph = StateGraph(ConsoleState)
    graph.add_node("classify_intent", classify_intent)
    graph.add_node("chitchat", chitchat)
    graph.add_node("action_agent", action_agent)
    graph.add_node("action_tools", action_tools)
    graph.add_node("inspect_action_tools", cast(Any, inspector(console.is_change)))
    graph.add_node("complete_card", complete_card_node)
    graph.add_node("await_action_approval", cast(Any, await_action_approval))
    graph.add_node("execute_action", execute_action)
    graph.add_node("check_figures", check_figures_node)
    graph.add_node("action_outcome", action_outcome)
    graph.add_node("compact", compact_node)

    graph.add_edge(START, "classify_intent")
    graph.add_conditional_edges(
        "classify_intent", route_after_classify, ["chitchat", "action_agent"]
    )
    graph.add_edge("chitchat", END)
    graph.add_conditional_edges("action_agent", route_after_action_agent)
    graph.add_edge("action_tools", "inspect_action_tools")
    graph.add_conditional_edges("inspect_action_tools", route_after_inspect)
    graph.add_conditional_edges("complete_card", cast(Any, route_after_complete))
    graph.add_conditional_edges("await_action_approval", route_after_approval)
    graph.add_edge("check_figures", "action_outcome")
    graph.add_edge("execute_action", "action_outcome")
    graph.add_edge("action_outcome", "compact")
    graph.add_edge("compact", END)
    return graph.compile(checkpointer=checkpointer)
