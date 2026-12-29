"""Shared capability awareness for Astra action agents.

An agent only has the tools for the areas picked for the turn, so it can wrongly
conclude it lacks an ability that lives in an unloaded area. These helpers list
every area in the prompt and give the agent a ``load_tools`` tool to open more.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

LOAD_TOOLS = "load_tools"

Catalog = dict[str, list[str]]

CAPABILITIES_GUIDE = (
    "\nCapabilities. You can only call the tools that are open now, but you "
    "can do more than they show. Only the areas this chat seems to need are "
    "open, so a missing tool does NOT mean you lack the ability. Before you "
    "ever say you cannot do something, or that you lack access:\n"
    "1. Check the loaded tools below and in your tool list.\n"
    "2. Check the other areas below. If the request fits one, call "
    "`load_tools` with that area's name, then continue with the new tools.\n"
    "Only say you cannot do something when no area below covers it. Never "
    "refuse because a tool is not loaded yet.\n"
    "Open now: {loaded}\n"
    "Other areas you can open with `load_tools`: {others}\n"
)

TOOL_LIST_GUIDE = (
    "\nCapabilities. These are all the tools you can call: {tools}.\n"
    "Before you say you cannot do something, check this list. If a tool "
    "covers it, use it.\n"
)


@tool(LOAD_TOOLS)
def load_tools(domains: list[str]) -> str:
    """Open more areas for this turn so their tools become callable.

    Use when the request needs an area that is not loaded yet. Pass one or
    two area names from the capabilities list.
    """
    return ", ".join(domains)


def _join(catalog: Catalog, names: list[str]) -> str:
    return "; ".join(f"{d} ({', '.join(catalog[d])})" for d in names) or "none"


def capabilities_prompt(catalog: Catalog, loaded_domains: list[str]) -> str:
    loaded = [d for d in catalog if d in loaded_domains]
    others = [d for d in catalog if d not in loaded]
    return CAPABILITIES_GUIDE.format(
        loaded=_join(catalog, loaded), others=_join(catalog, others)
    )


def tool_list_prompt(names: list[str]) -> str:
    return TOOL_LIST_GUIDE.format(tools=", ".join(names) or "none")


def load_tools_replies(
    calls: list[dict[str, Any]], current: list[str], catalog: Catalog
) -> tuple[list[ToolMessage], list[str]]:
    """Answer ``load_tools`` calls and return the widened domain list."""
    domains = list(current)
    replies: list[ToolMessage] = []
    for call in calls:
        raw = (call.get("args") or {}).get("domains")
        asked = [str(item) for item in raw] if isinstance(raw, list) else []
        opened = [d for d in asked if d in catalog]
        for domain in opened:
            if domain not in domains:
                domains.append(domain)
        if opened:
            detail = "; ".join(f"{d}: {', '.join(catalog[d])}" for d in opened)
            content = f"Loaded. You can now call: {detail}"
        else:
            content = f"No such area. Available: {', '.join(catalog)}"
        replies.append(
            ToolMessage(content=content, tool_call_id=str(call.get("id") or ""))
        )
    return replies, domains


async def run_tools_with_loading(
    state: dict[str, Any],
    *,
    catalog: Catalog,
    tools_for: Callable[[list[str]], list[Any]],
    audience: str,
    session: Any = None,
) -> dict[str, Any]:
    """Run a turn's tool calls, answering ``load_tools`` and widening domains."""
    from app.ai.core.guardrails import run_guarded_tools

    domains = list(state.get("domains") or [])
    messages = state.get("messages") or []
    last = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
    calls = list(getattr(last, "tool_calls", None) or [])
    loads = [c for c in calls if c.get("name") == LOAD_TOOLS]
    if not loads:
        bound = tools_for(domains)
        if not bound:
            return {}
        return await run_guarded_tools(
            state, bound, audience=cast(Any, audience), session=session
        )

    replies, domains = load_tools_replies(loads, domains, catalog)
    out: dict[str, Any] = {"messages": replies, "domains": domains}
    rest = [c for c in calls if c.get("name") != LOAD_TOOLS]
    bound = tools_for(domains)
    if not rest or not bound or last is None:
        return out
    trimmed = AIMessage(content=last.content, tool_calls=rest, id=last.id)
    sub_state = {
        **state,
        "messages": [*[m for m in messages if m is not last], trimmed],
    }
    ran = await run_guarded_tools(
        sub_state, bound, audience=cast(Any, audience), session=session
    )
    out["messages"] = [*replies, *(ran.get("messages") or [])]
    if "decision_meta" in ran:
        out["decision_meta"] = ran["decision_meta"]
    return out
