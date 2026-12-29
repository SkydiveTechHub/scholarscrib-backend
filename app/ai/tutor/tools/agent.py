"""Tutor action-agent nodes: account tools with HITL before writes.

Shared inspect/await/route helpers live in ``app.ai.core.action``; this
module owns the student-specific agent, execute, and outcome nodes.
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from app.ai.core.action import (
    action_history,
    await_action_approval,
    inspector,
    route_after_action_agent,
    route_after_approval,
    route_after_inspect,
    tool_list_prompt,
)
from app.ai.core.action.complete import complete_card, route_after_complete
from app.ai.core.action.steps import run_pending
from app.ai.core.action.tool_calls import ask_with_tools
from app.ai.core.caching import system_message
from app.ai.core.grounding import check_figures
from app.ai.core.guardrails import apply_output_guard, guard_output
from app.ai.core.llm import get_chat_model
from app.ai.core.run_record import current_record
from app.ai.core.summary import recent_messages, summary_text
from app.ai.tutor.prompts import ACTION_A2UI_ADDENDUM, ACTION_SYSTEM
from app.ai.tutor.tools import tutor_action_tools
from app.ai.tutor.tools.context import get_tool_context
from app.ai.tutor.tools.memory import REMEMBER, execute_remember
from app.ai.tutor.tools.registry import is_change
from app.ai.tutor.tools.study_plan import execute_study_plan_action
from app.core.config import settings
from app.core.errors import ApiError

# Re-export for graph wiring and tests.
__all__ = [
    "action_agent_node",
    "action_outcome_node",
    "await_action_approval",
    "check_figures_node",
    "complete_card_node",
    "execute_action_node",
    "inspect_action_tools",
    "route_after_action_agent",
    "route_after_approval",
    "route_after_complete",
    "route_after_inspect",
    "action_history",
    "_action_history",
]

_action_history = action_history
inspect_action_tools = inspector(is_change)
_TEACHING_TOOLS = frozenset({"create_quiz", "search_study_material"})


async def _ask(state: dict[str, Any], *extra: HumanMessage) -> AIMessage:
    """One turn of the agent; ``extra`` is read once and never stored."""
    tools = tutor_action_tools()
    model = get_chat_model()
    history = action_history(recent_messages(state), limit=None)
    prompt = ACTION_SYSTEM + tool_list_prompt([str(t.name) for t in tools])
    if settings.ai_tutor_a2ui_enabled:
        prompt += ACTION_A2UI_ADDENDUM
    current_record().note_prompt(prompt)
    return await ask_with_tools(
        model,
        tools,
        [system_message(model, prompt, summary_text(state)), *history, *extra],
        said=state.get("messages") or [],
    )


async def action_agent_node(state: dict[str, Any]) -> dict[str, Any]:
    return {"messages": [await _ask(state)]}


async def complete_card_node(state: dict[str, Any]) -> dict[str, Any]:
    return await complete_card(state, _ask)


async def check_figures_node(state: dict[str, Any]) -> dict[str, Any]:
    """Only for answers about the student's account. Teaching makes new numbers,
    and study advice is full of "30 minutes"."""
    return await check_figures(
        state,
        lambda: get_chat_model(),
        skip_after=_TEACHING_TOOLS,
        ignore_durations=True,
        tools=tutor_action_tools,
    )


async def execute_action_node(state: dict[str, Any]) -> dict[str, Any]:
    ctx = get_tool_context()

    async def run_one(name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == REMEMBER:
                return await execute_remember(ctx, args)
            return await execute_study_plan_action(ctx, name, args)
        except ApiError as exc:
            return {"ok": False, "error": str(exc), "tool": name}

    result = await run_pending(state, run_one, ctx.session)
    return {"action_result": result, "pending_action": None}


async def action_outcome_node(state: dict[str, Any]) -> dict[str, Any]:
    result = state.get("action_result")
    decision = state.get("action_decision") or {}
    text: str | None = None
    if isinstance(result, dict):
        if result.get("ok"):
            # No raw ids in the reply: the card links to the plan instead.
            text = str(result.get("message") or "Done.")
        else:
            text = str(result.get("error") or "I couldn't complete that.")
    elif decision.get("approved") is False:
        pending = state.get("pending_action") or {}
        text = (
            "Okay, I won't remember that."
            if pending.get("tool") == REMEMBER
            else "Okay — I won't make that change."
        )
    if text is None:
        return {}
    guard = await guard_output(text, audience="student")
    text = apply_output_guard(text, guard, audience="student")
    out: dict[str, Any] = {
        "messages": [AIMessage(content=text)],
        "pending_action": None,
        "action_decision": None,
    }
    if guard.action != "pass":
        out["decision_meta"] = guard.as_meta()
        out["decision_trace"] = [guard.as_meta()]
    return out
