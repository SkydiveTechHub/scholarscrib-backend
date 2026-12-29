"""Trim and repair tool-call windows for action-agent LLM turns.

Anthropic (and similar) reject a ``tool_result`` whose matching
``tool_use`` is missing or not adjacent. After ``trim_messages`` cuts the
middle of history, we drop orphaned results so the next model call stays valid.
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.messages.utils import trim_messages

from app.ai.core.message_text import with_note

_ACTION_HISTORY_LIMIT = 12


def _tool_ids(message: AIMessage) -> set[str]:
    ids: set[str] = set()
    for call in message.tool_calls or []:
        call_id = call.get("id")
        if call_id:
            ids.add(str(call_id))
    content = message.content
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                block_id = block.get("id")
                if block_id:
                    ids.add(str(block_id))
    return ids


def _without_open_tool_call(messages: list) -> list:
    """Drop a trailing assistant tool call that never received its results."""
    while messages and (
        isinstance(messages[-1], ToolMessage)
        or (isinstance(messages[-1], AIMessage) and _tool_ids(messages[-1]))
    ):
        messages.pop()
    return messages


def _repair_tool_pairs(window: list) -> list:
    """Drop tool results whose tool_use was trimmed out of the window."""
    repaired: list = []
    pending: set[str] | None = None
    for message in window:
        if isinstance(message, ToolMessage):
            tool_id = str(message.tool_call_id or "")
            if pending and tool_id in pending:
                repaired.append(message)
                pending.discard(tool_id)
                if not pending:
                    pending = None
            continue
        if pending:
            _without_open_tool_call(repaired)
            pending = None
        if isinstance(message, AIMessage) and _tool_ids(message):
            pending = set(_tool_ids(message))
        repaired.append(message)
    if pending:
        _without_open_tool_call(repaired)
    return repaired


_THINKING_BLOCKS = {"thinking", "redacted_thinking"}


def _strip_thinking(message: AIMessage) -> AIMessage:
    content = message.content
    if not isinstance(content, list):
        return message
    kept = [
        block
        for block in content
        if not (isinstance(block, dict) and block.get("type") in _THINKING_BLOCKS)
    ]
    if len(kept) == len(content):
        return message
    return message.model_copy(update={"content": kept})


def _drop_thinking(window: list) -> list:
    """Remove thinking blocks from every replayed assistant message.

    Anthropic binds a thinking signature to everything that preceded the block:
    the system prompt, the tools and all earlier messages. Replaying history
    changes that prefix (the window is trimmed, the prompt differs per turn,
    ``load_tools`` widens the tool set mid-turn), so the signature is rejected
    with a 400. Omitting thinking blocks from input is allowed, and nothing here
    enables extended thinking explicitly, so the model simply thinks afresh.
    """
    return [_strip_thinking(m) if isinstance(m, AIMessage) else m for m in window]


def action_history(
    messages: list, *, limit: int | None = _ACTION_HISTORY_LIMIT
) -> list:
    """Trim like LangGraph's ``trim_messages`` example, then drop broken pairs.

    ``start_on="human"`` and ``end_on=("human", "tool")`` keep the window valid
    at the ends. A tool result whose assistant tool call was cut out of the
    middle is removed afterward, because ``trim_messages`` leaves that result
    in place. ``limit=None`` keeps everything, for a chat that is summarised.
    """
    typed = [
        with_note(message) if isinstance(message, HumanMessage) else message
        for message in messages
        if isinstance(message, HumanMessage | AIMessage | ToolMessage)
    ]
    if not typed:
        return []
    window = typed
    if limit is not None:
        window = list(
            trim_messages(
                typed,
                max_tokens=limit,
                strategy="last",
                token_counter=len,
                start_on="human",
                end_on=("human", "tool"),
            )
        )
    repaired = _repair_tool_pairs(window)
    if repaired:
        return _drop_thinking(repaired)
    return [message for message in typed if isinstance(message, HumanMessage)][-1:]


# Back-compat alias used by older tests / call sites during the move.
_action_history = action_history
