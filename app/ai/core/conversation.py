"""What a new turn adds to a thread's graph state.

The checkpoint already holds the conversation, and ``add_messages`` appends
anything whose id it has not seen. So a turn sends only its new question, under
its database id. Sending the whole history again stored every message once more
per turn.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
)
from langgraph.graph.message import REMOVE_ALL_MESSAGES

from app.ai.core.message_text import NOTE_KEY, visible_assistant_text
from app.ai.core.notes import sent_note

# Threads whose state has no version were saved with repeated messages. They
# are rebuilt from the database on their next turn.
HISTORY_VERSION = 1


class ChatRow(Protocol):
    """A saved message of any Astra."""

    @property
    def id(self) -> Any: ...
    @property
    def role(self) -> Any: ...
    @property
    def content(self) -> Any: ...


def turn_messages(
    values: Mapping[str, Any] | None,
    rows: Sequence[ChatRow],
    question_id: str,
    page: str = "",
) -> list[BaseMessage]:
    """The messages to send the graph for the question ``question_id``.

    ``values`` is the thread's current state and ``rows`` its saved messages,
    the question included. ``page`` is the line about the page that is open.
    """
    question = next(row for row in rows if row.id == question_id)
    earlier = [row for row in rows if row.id != question_id]
    values = values or {}
    if values.get("history_version") != HISTORY_VERSION:
        return [
            RemoveMessage(id=REMOVE_ALL_MESSAGES),
            *_from_rows(earlier, question, page),
        ]
    return [
        *_unfinished_reply(values.get("messages") or [], earlier),
        _question(question, [page]),
    ]


def _from_rows(
    earlier: Sequence[ChatRow], question: ChatRow, page: str
) -> list[BaseMessage]:
    messages: list[BaseMessage] = []
    notes: list[str] = []
    for row in [*earlier, question]:
        if row.role == "system":
            notes.append(row.content)
        elif row.role == "assistant":
            messages.append(AIMessage(content=row.content, id=row.id))
        elif row.role == "user":
            here = [page] if row is question else []
            messages.append(_question(row, [*here, *notes]))
            notes = []
    return messages


def _question(row: ChatRow, notes: Sequence[str]) -> HumanMessage:
    sent = sent_note(getattr(row, "created_at", None))
    note = "\n".join(filter(None, (sent, *notes)))
    return HumanMessage(
        content=row.content,
        id=row.id,
        additional_kwargs={NOTE_KEY: note} if note else {},
    )


def _unfinished_reply(
    messages: Sequence[BaseMessage], earlier: Sequence[ChatRow]
) -> list[BaseMessage]:
    """The part of the last reply that was saved but never reached the state,
    because the user stopped it or the run failed."""
    if last_answer(messages):
        return []
    asked = next((m.id for m in reversed(messages) if isinstance(m, HumanMessage)), "")
    start = next((i for i, row in enumerate(earlier) if row.id == asked), None)
    if start is None:
        return []
    found: list[BaseMessage] = []
    for row in earlier[start + 1 :]:
        if row.role == "user":
            break
        if row.role == "assistant" and row.content:
            found.append(AIMessage(content=row.content, id=row.id))
    return found


def last_answer(messages: Sequence[BaseMessage]) -> str:
    """The visible reply to the latest question, or "" when it has none yet."""
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return ""
        if isinstance(message, AIMessage):
            text = visible_assistant_text(message.content)
            if text:
                return text
    return ""


async def replace_last_answer(graph: Any, config: Any, text: str) -> None:
    """Swap a blocked answer for the safe reply in the graph state too, so the
    model does not read it back on the next turn."""
    messages = (await graph.aget_state(config)).values.get("messages") or []
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return
        if isinstance(message, AIMessage) and visible_assistant_text(message.content):
            swap = AIMessage(content=text, id=message.id)
            # ``compact`` is every Astra graph's last node, so nothing runs next.
            await graph.aupdate_state(config, {"messages": [swap]}, as_node="compact")
            return
