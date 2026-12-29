"""Prompt caching: pay full price for the same instructions only once.

A provider charges far less for the start of a request it has just seen. The
start has to be identical, so every request is built in this order:

    tools → instructions that never change → chat summary → conversation

OpenAI models find the repeated part themselves. Claude has to be told where it
ends, which is all the marks here do; for other models they change nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.messages import SystemMessage
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool

_MARK = {"type": "ephemeral"}


def _needs_marks(model: Any) -> bool:
    return getattr(model, "_llm_type", None) == "anthropic-chat"


def system_message(model: Any, stable: str, changing: str = "") -> SystemMessage:
    """The part every request shares, then the part that belongs to this chat."""
    if not _needs_marks(model):
        return SystemMessage(content="\n\n".join(filter(None, (stable, changing))))
    blocks: list[str | dict] = [
        {"type": "text", "text": stable, "cache_control": _MARK}
    ]
    if changing:
        blocks.append({"type": "text", "text": changing})
    return SystemMessage(content=blocks)


def shared_tools(model: Any, tools: Sequence[BaseTool]) -> list[Any]:
    """``tools`` in the given order, marked as reusable up to the last one."""
    if not tools or not _needs_marks(model):
        return list(tools)
    last = convert_to_openai_tool(tools[-1])["function"]
    marked = {
        "name": last["name"],
        "description": last.get("description", ""),
        "input_schema": last.get("parameters") or {"type": "object"},
        "cache_control": _MARK,
    }
    return [*tools[:-1], marked]


def conversation_cache(model: Any) -> dict[str, Any]:
    """Arguments for ``ainvoke`` that store the conversation so far, so the next
    tool round and the next question read it back."""
    return {"cache_control": _MARK} if _needs_marks(model) else {}
