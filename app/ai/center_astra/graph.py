"""Center Tutor Astra graph. Tools stay out of the student tutor registry."""

from __future__ import annotations

from typing import Any

from app.ai.center_astra.context import get_center_astra_context
from app.ai.center_astra.execute import execute_center_astra_action
from app.ai.center_astra.prompts import ACTION_SYSTEM, CHITCHAT_SYSTEM, ROUTER_PROMPT
from app.ai.center_astra.tools import ensure_center_astra_tools, tools_for
from app.ai.center_astra.tools.registry import DOMAINS, capability_catalog, is_change
from app.ai.core.action import capabilities_prompt
from app.ai.core.action.console_graph import (
    Console,
    ConsoleState,
    build_console_graph,
    match_areas,
    outcome_update,
    route_after_classify,
)
from app.ai.core.genui.guidance import TOOL_CARDS_GUIDANCE
from app.ai.core.greetings import is_greeting
from app.ai.core.guardrails import guard_output
from app.ai.core.llm import get_chat_model, get_grader_model
from app.core.config import settings

__all__ = [
    "RECURSION_LIMIT",
    "action_outcome_node",
    "CenterAstraState",
    "build_center_astra_graph",
    "classify_route",
    "get_center_astra_graph",
    "pick_domains",
    "route_after_classify",
]

RECURSION_LIMIT = 40

_DOMAIN_WORDS: dict[str, tuple[str, ...]] = {
    "results": (
        "result",
        "score",
        "average",
        "overview",
        "item analysis",
        "hardest",
        "overdue",
        "not started",
        "completion",
        "who struggled",
        "performance",
    ),
    "assignments": (
        "assignment",
        "quiz",
        "draft",
        "publish",
        "retry",
        "revision",
        "past paper",
        "mock",
    ),
    "recommendations": (
        "recommend",
        "recommendation",
        "message student",
        "follow up",
        "nudge",
    ),
    "roster": ("roster", "group", "students in", "members"),
}

CenterAstraState = ConsoleState


def pick_domains(question: str) -> list[str]:
    """Up to two domains. Empty when the wording is not specific."""
    return match_areas(question, _DOMAIN_WORDS)


def classify_route(question: str) -> str | None:
    """``chitchat``, ``work``, or None when a model should decide."""
    if is_greeting(question):
        return "chitchat"
    return "work" if pick_domains(question) else None


def _action_prompt(domains: str, *, is_owner: bool = False) -> str:
    names = [item.strip() for item in domains.split(",") if item.strip()]
    text = ACTION_SYSTEM
    text += capabilities_prompt(capability_catalog(is_owner=is_owner), names)
    if settings.ai_center_astra_a2ui_enabled:
        text += TOOL_CARDS_GUIDANCE
    return text


# Read when called, so a test can swap one out on this module.
_CONSOLE = Console(
    label="center astra",
    audience="admin",
    areas=DOMAINS,
    area_words=_DOMAIN_WORDS,
    default_area="results",
    router_prompt=ROUTER_PROMPT,
    chitchat_prompt=CHITCHAT_SYSTEM,
    no_tools_reply="I don't have tools for that area right now.",
    action_prompt=_action_prompt,
    chat_model=lambda: get_chat_model(),
    grader_model=lambda: get_grader_model(),
    guard_output=lambda text, **kwargs: guard_output(text, **kwargs),
    ensure_tools=ensure_center_astra_tools,
    context=get_center_astra_context,
    tools_for=tools_for,
    catalog=capability_catalog,
    execute=execute_center_astra_action,
    is_change=is_change,
)


async def action_outcome_node(state: ConsoleState) -> dict[str, Any]:
    return await outcome_update(_CONSOLE, state)


def build_center_astra_graph(checkpointer: Any = None) -> Any:
    return build_console_graph(_CONSOLE, checkpointer=checkpointer)


def get_center_astra_graph(checkpointer: Any = None) -> Any:
    return build_center_astra_graph(checkpointer=checkpointer)
