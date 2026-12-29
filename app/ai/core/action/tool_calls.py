"""Limits on an answer's lookups: 20 s for one, 60 s for all of them, 8 rounds.

When they are used up the model answers with what it has found.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.prebuilt import ToolNode

from app.ai.core.caching import conversation_cache, shared_tools
from app.ai.core.message_text import visible_assistant_text
from app.ai.core.results import error_text
from app.ai.core.run_record import current_record
from app.database.db import async_session

TOOL_SECONDS = 20.0
ANSWER_TOOL_SECONDS = 60.0
MAX_ROUNDS = 8

NO_TIME_LEFT = (
    "The time for lookups in this answer is used up. Answer with what you have, "
    "and say what you couldn't check."
)
_WRAP_UP = (
    "[Automatic note] You have used all the lookups for this answer. Do not call "
    "a tool. Answer now with what you found, and say what you couldn't check."
)
_RAN_OUT = (
    "I ran out of lookups before I could finish that. Try asking for one part at a "
    "time."
)


def lookup_rounds(messages: Sequence[BaseMessage]) -> int:
    """How many times tools have been called for the latest question."""
    rounds = 0
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, AIMessage) and message.tool_calls:
            rounds += 1
    return rounds


async def ask_with_tools(
    model: Any,
    tools: list[Any],
    messages: list[BaseMessage],
    *,
    said: Sequence[BaseMessage],
) -> AIMessage:
    """One model turn that may call tools, or must answer once they are spent.

    ``said`` is the chat as stored, which the rounds are counted from.
    """
    spent = (
        lookup_rounds(said) >= MAX_ROUNDS
        or current_record().tool_seconds >= ANSWER_TOOL_SECONDS
    )
    if spent:
        messages = [*messages, HumanMessage(content=_WRAP_UP)]
    response = await model.bind_tools(shared_tools(model, tools)).ainvoke(
        messages, **conversation_cache(model)
    )
    if spent and response.tool_calls:
        text = visible_assistant_text(response.content)
        return AIMessage(content=text or _RAN_OUT, id=response.id)
    return response


async def tool_context[C](load: Callable[..., Awaitable[C]], *ids: str) -> C:
    """An answer's tool context, on a database session of its own, so a failed
    lookup cannot undo the chat's. Close ``context.session`` afterwards."""
    session = async_session()
    try:
        return await load(session, *ids)
    except BaseException:
        await session.close()
        raise


async def _settle(session: Any, message: Any) -> None:
    """End the transaction of one call. A failed or cancelled query leaves the
    session unusable until it is rolled back, which would fail the next call."""
    if session is None:
        return
    content = str(getattr(message, "content", ""))
    failed = getattr(message, "status", None) == "error" or content.startswith(
        '{"ok": false'
    )
    if failed:
        await session.rollback()
    else:
        await session.commit()


async def run_calls(
    tools: list[Any], state: dict[str, Any], session: Any = None
) -> dict[str, Any]:
    """Run a round's calls, each within its time.

    They take turns, because they share one database session. ``session`` must
    belong to the tools alone: it is committed or rolled back after every call.
    """
    lock = asyncio.Lock()
    record = current_record()

    async def in_turn(request: Any, execute: Callable[[Any], Awaitable[Any]]) -> Any:
        async with lock:
            call = request.tool_call

            def refuse(text: str) -> ToolMessage:
                return ToolMessage(
                    content=text,
                    tool_call_id=str(call.get("id") or ""),
                    name=str(call.get("name") or "tool"),
                    status="error",
                )

            left = ANSWER_TOOL_SECONDS - record.tool_seconds
            if left <= 0:
                return refuse(NO_TIME_LEFT)
            began = time.monotonic()
            try:
                async with asyncio.timeout(min(TOOL_SECONDS, left)):
                    message = await execute(request)
            except TimeoutError as error:
                message = refuse(error_text(error))
            finally:
                record.tool_seconds += time.monotonic() - began
            try:
                await _settle(session, message)
            except Exception as error:
                await session.rollback()
                return refuse(error_text(error))
            return message

    node = ToolNode(tools, handle_tool_errors=_plain, awrap_tool_call=in_turn)
    return await node.ainvoke(state)


def _plain(error: Exception) -> str:
    return error_text(error)
