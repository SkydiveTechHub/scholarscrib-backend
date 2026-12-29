"""Facts that were true when a question was sent, kept with that question.

They are written once and shown above the question's text every time the model
reads the chat. In the system prompt they would change on each turn, and the
provider could no longer reuse anything after them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.messages import BaseMessage, HumanMessage

from app.ai.core.message_text import NOTE_KEY

_LAGOS = ZoneInfo("Africa/Lagos")


def sent_note(when: Any) -> str:
    """The time a question was sent, or "" when it is not known."""
    if not isinstance(when, datetime):
        return ""
    local = when.astimezone(_LAGOS)
    return f"Sent: {local:%A} {local.day} {local:%B %Y, %H:%M} (Lagos time)"


def note_of(message: BaseMessage) -> str:
    return str(message.additional_kwargs.get(NOTE_KEY) or "")


def add_note(message: HumanMessage, note: str) -> HumanMessage:
    """A copy of ``message`` with ``note`` added. The id stays, so returning it
    from a node replaces the stored message."""
    joined = "\n".join(filter(None, (note_of(message), note)))
    kwargs = {**message.additional_kwargs, NOTE_KEY: joined}
    return message.model_copy(update={"additional_kwargs": kwargs})


def without_lines(message: HumanMessage, drop: Callable[[str], bool]) -> HumanMessage:
    """``message`` without the note lines to ``drop``. The same one if none are."""
    lines = note_of(message).splitlines()
    kept = [line for line in lines if not drop(line)]
    if len(kept) == len(lines):
        return message
    kwargs = {**message.additional_kwargs, NOTE_KEY: "\n".join(kept)}
    return message.model_copy(update={"additional_kwargs": kwargs})


def unseen_lines(messages: Sequence[BaseMessage], lines: Sequence[str]) -> list[str]:
    """The lines no note in ``messages`` already has."""
    seen = {line for m in messages for line in note_of(m).splitlines()}
    return [line for line in dict.fromkeys(lines) if line and line not in seen]
