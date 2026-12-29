"""Admin Astra graph. Tools, prompts, and permissions stay out of the student tutor."""

from __future__ import annotations

from typing import Any

from app.ai.admin.context import get_admin_tool_context
from app.ai.admin.execute import execute_admin_action
from app.ai.admin.prompts import ACTION_SYSTEM, CHITCHAT_SYSTEM, ROUTER_PROMPT
from app.ai.admin.tools import ensure_admin_tools, tools_for
from app.ai.admin.tools.registry import DOMAINS, capability_catalog, is_change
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
    "AdminAstraState",
    "build_admin_graph",
    "classify_route",
    "get_admin_graph",
    "pick_domains",
    "route_after_classify",
]

RECURSION_LIMIT = 40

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

AdminAstraState = ConsoleState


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
    if settings.ai_admin_astra_a2ui_enabled:
        text += TOOL_CARDS_GUIDANCE
    return text


# Read when called, so a test can swap one out on this module.
_CONSOLE = Console(
    label="admin astra",
    audience="admin",
    areas=DOMAINS,
    area_words=_DOMAIN_WORDS,
    default_area="dashboard",
    router_prompt=ROUTER_PROMPT,
    chitchat_prompt=CHITCHAT_SYSTEM,
    no_tools_reply="That area is limited to the owner account.",
    action_prompt=_action_prompt,
    chat_model=lambda: get_chat_model(),
    grader_model=lambda: get_grader_model(),
    guard_output=lambda text, **kwargs: guard_output(text, **kwargs),
    ensure_tools=ensure_admin_tools,
    context=get_admin_tool_context,
    tools_for=tools_for,
    catalog=capability_catalog,
    execute=execute_admin_action,
    is_change=is_change,
)


async def action_outcome_node(state: ConsoleState) -> dict[str, Any]:
    return await outcome_update(_CONSOLE, state)


def build_admin_graph(checkpointer: Any = None) -> Any:
    return build_console_graph(_CONSOLE, checkpointer=checkpointer)


def get_admin_graph(checkpointer: Any = None) -> Any:
    return build_admin_graph(checkpointer=checkpointer)
