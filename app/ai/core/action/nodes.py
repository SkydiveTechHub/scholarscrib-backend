"""Shared HITL action-subgraph nodes and routers.

Product graphs own ``action_agent`` / ``execute_action`` / ``action_outcome``
(different tools and execute paths). Both wire these inspect/await/route
helpers so interrupt + resume behave the same.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.prebuilt import tools_condition
from langgraph.types import interrupt

from app.ai.core.action.steps import pending_change


def inspector(
    is_change: Callable[[str], bool],
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """The inspect node for a product. ``is_change`` tells its changing tools
    from its lookups, so the card can admit a change that could not be prepared."""

    def inspect(state: dict[str, Any]) -> dict[str, Any]:
        found = pending_change(state.get("messages") or [], is_change)
        return {"pending_action": found}

    return inspect


def inspect_action_tools(state: dict[str, Any]) -> dict[str, Any]:
    """Park every change the last round of tools proposed as one pending card."""
    return {"pending_action": pending_change(state.get("messages") or [])}


def route_after_action_agent(state: dict[str, Any]) -> str:
    if tools_condition(state) == "tools":
        return "action_tools"
    return "check_figures"


def route_after_inspect(state: dict[str, Any]) -> str:
    if state.get("pending_action"):
        return "complete_card"
    return "action_agent"


def await_action_approval(state: dict[str, Any]) -> dict[str, Any]:
    """LangGraph interrupt: client must resume with approve/reject (+ optional args)."""
    pending = state.get("pending_action")
    if not pending:
        return {}
    decision = interrupt(pending)
    if not isinstance(decision, dict):
        decision = {"approved": False}
    return {"action_decision": decision}


def route_after_approval(state: dict[str, Any]) -> str:
    decision = state.get("action_decision") or {}
    if decision.get("approved"):
        return "execute_action"
    return "action_outcome"
