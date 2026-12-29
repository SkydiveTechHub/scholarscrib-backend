"""Extract student-visible text from model message content."""

from __future__ import annotations

import re
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

# Where a question keeps context the student did not type (their wrong answer).
NOTE_KEY = "astra_note"

_THINKING_BLOCK_TYPES = frozenset(
    {"thinking", "reasoning", "redacted_thinking", "reasoning_content"}
)
_THINKING_TAG_RE = re.compile(
    r"<(thinking|reasoning|think)>[\s\S]*?</\1>",
    re.IGNORECASE,
)


def visible_assistant_text(content: Any, *, strip: bool = True) -> str:
    """Return only final answer text (skip thinking / reasoning blocks).

    Pass ``strip=False`` for a streamed chunk: a token's leading space or
    newline is part of the answer ("Great" + " question"), and stripping it
    glues words together and flattens markdown structure.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return _strip_thinking_tags(content, strip=strip)
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            text = _block_visible_text(block)
            if text:
                parts.append(text)
        return _strip_thinking_tags("".join(parts), strip=strip)
    return _strip_thinking_tags(str(content), strip=strip)


def _block_visible_text(block: Any) -> str:
    if isinstance(block, str):
        return block
    if isinstance(block, dict):
        btype = block.get("type")
        if btype in _THINKING_BLOCK_TYPES:
            return ""
        if btype in ("text", "output_text") or (btype is None and "text" in block):
            return str(block.get("text") or "")
        return ""
    btype = getattr(block, "type", None)
    if btype in _THINKING_BLOCK_TYPES:
        return ""
    if btype in ("text", "output_text", None):
        text = getattr(block, "text", None)
        if text:
            return str(text)
    return ""


def with_note(message: HumanMessage) -> HumanMessage:
    """The question as the model reads it: its note first, then the text."""
    note = message.additional_kwargs.get(NOTE_KEY)
    if not note or not isinstance(message.content, str):
        return message
    return HumanMessage(
        content=f"<context>\n{note}\n</context>\n\n{message.content}", id=message.id
    )


def dialogue_without_tool_calls(
    messages: list[BaseMessage], *, limit: int | None = None
) -> list[BaseMessage]:
    """Human and assistant text, with tool calls left out.

    Anthropic rejects an assistant ``tool_use`` unless the next message holds
    every matching ``tool_result``. Chitchat and answers do not replay tools.
    """
    cleaned: list[BaseMessage] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            cleaned.append(with_note(message))
            continue
        if not isinstance(message, AIMessage):
            continue
        text = visible_assistant_text(message.content)
        if text:
            cleaned.append(AIMessage(content=text))
    if limit is None:
        return cleaned
    return cleaned[-limit:]


def _strip_thinking_tags(text: str, *, strip: bool = True) -> str:
    cleaned = _THINKING_TAG_RE.sub("", text or "")
    return cleaned.strip() if strip else cleaned
