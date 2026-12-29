"""What Astra remembers about a student.

A memory is saved only when the student asked for it or approved a card. It is
checked first: no contact details, no scores, nothing copied from a lookup. The
same thing said twice updates one memory. Memories end after 180 days unless
the student keeps them. A question gets the five that fit it best.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.core.ids import cuid
from app.core.timeutil import utcnow
from app.database.models import TutorMemory
from app.database.repositories.tutor_memory import tutor_memories_repository

KEEP_DAYS = 180
MAX_PER_STUDENT = 50
MAX_LENGTH = 300
TOP = 5
SAME_WORDS = 0.8

_DATE = re.compile(
    r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b"
    r"|\b(?:19|20)\d{2}\s*[/-]\s*(?:19|20)\d{2}\b"
)
_LONG_NUMBER = re.compile(r"\+?\d[\d\s().-]{6,}\d")
_CONTACT = re.compile(
    r"[\w.+-]+@[\w-]+\.\w+"
    r"|https?://|\bwww\."
    r"|(?:^|\s)@\w{2,}"
    r"|\b\d+[a-z]?,?\s+(?:\w+\s+){1,3}(?:street|road|avenue|crescent|estate)\b",
    re.IGNORECASE,
)
_SCORE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|percent\b|/\s*\d+|out\s+of\s+\d+)"
    r"|\b\d{2,3}\s+(?:in|on)\s+[a-z]"
    r"|\b(?:scored?|got|marks?|graded?|grades?)\b[^.]{0,30}?(?:\b\d+|\b[A-F][1-9]\b)",
    re.IGNORECASE,
)
_PAST = re.compile(
    r"\b(?:scored|got|graded|my\s+(?:score|mark|grade))\b", re.IGNORECASE
)
_GOAL = re.compile(r"\b(?:target|aim|aims|aiming|goal|want|wants|hope|hopes)\b", re.I)


def tidy(text: str) -> str:
    return " ".join(text.split())[:MAX_LENGTH]


def unsafe_reason(text: str, untrusted: Sequence[str] = ()) -> str | None:
    """Why ``text`` can't be remembered, or None."""
    undated = _DATE.sub(" ", text)
    phone = any(
        sum(c.isdigit() for c in m.group()) >= 7 for m in _LONG_NUMBER.finditer(undated)
    )
    if phone or _CONTACT.search(undated):
        return "it has contact details"
    # "Aiming for 300 in JAMB" is a goal. "Scored 180 in JAMB" goes out of date.
    if _SCORE.search(undated) and (_PAST.search(undated) or not _GOAL.search(undated)):
        return "it has a score, and scores change. I can look yours up instead"
    lowered = tidy(text).lower()
    if len(lowered) >= 20 and any(
        lowered in " ".join(content.lower().split()) for content in untrusted
    ):
        return "it came from a lookup, not from you"
    return None


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def same(a: str, b: str) -> bool:
    if tidy(a).lower() == tidy(b).lower():
        return True
    left, right = words(a), words(b)
    return bool(left | right) and len(left & right) / len(left | right) >= SAME_WORDS


def best_for(memories: Sequence[TutorMemory], question: str) -> list[TutorMemory]:
    """The ``TOP`` memories for ``question``: most shared words, then
    preferences, which shape any answer, then the newest."""
    asked = words(question)
    return sorted(
        memories,
        key=lambda m: (-len(asked & words(m.text)), m.kind != "preference"),
    )[:TOP]


def memory_out(memory: TutorMemory) -> dict[str, Any]:
    return {
        "id": memory.id,
        "kind": memory.kind,
        "text": memory.text,
        "expiresAt": memory.expires_at,
        "lastUsedAt": memory.last_used_at,
        "createdAt": memory.created_at,
    }


def checked(text: str, untrusted: Sequence[str] = ()) -> str:
    """``text`` ready to save, or a 400 that says why not."""
    text = tidy(text)
    if len(text) < 3:
        raise ApiError(400, "Write what Astra should remember")
    reason = unsafe_reason(text, untrusted)
    if reason:
        raise ApiError(400, f"I can't remember that: {reason}.")
    return text


async def save_memory(
    session: AsyncSession, user_id: str, text: str, kind: str
) -> tuple[TutorMemory, bool]:
    """Save ``text``, already checked. True when it updated an older memory."""
    now = utcnow()
    live = await tutor_memories_repository.live(session, user_id, now)
    match = next((m for m in live if same(m.text, text)), None)
    if match is None and len(live) >= MAX_PER_STUDENT:
        raise ApiError(
            400,
            f"I already remember {MAX_PER_STUDENT} things about you. Remove one in "
            "Settings first.",
        )
    memory = match or TutorMemory(id=cuid(), user_id=user_id)
    memory.text = text
    memory.kind = kind
    memory.expires_at = now + timedelta(days=KEEP_DAYS)
    memory.updated_at = now
    await tutor_memories_repository.add(session, memory, flush=True)
    return memory, match is not None


async def recall(
    session: AsyncSession, user_id: str, question: str
) -> tuple[list[str], list[str]]:
    """Everything remembered, and the part worth telling Astra for ``question``."""
    now = utcnow()
    live = await tutor_memories_repository.live(session, user_id, now)
    chosen = best_for(live, question)
    known, told = [m.text for m in live], [m.text for m in chosen]
    if chosen:
        await tutor_memories_repository.update_where(
            session,
            # Being used is not an edit, so the order stays.
            {"last_used_at": now, "updated_at": TutorMemory.updated_at},
            TutorMemory.id.in_([m.id for m in chosen]),
        )
    return known, told


async def _mine(session: AsyncSession, user_id: str, memory_id: str) -> TutorMemory:
    memory = await tutor_memories_repository.mine(session, user_id, memory_id, utcnow())
    if memory is None:
        raise ApiError(404, "Memory not found")
    return memory


class ListTutorMemoriesService:
    def __init__(self, session: AsyncSession, user_id: str) -> None:
        self.session = session
        self.user_id = user_id

    async def process(self) -> dict:
        rows = await tutor_memories_repository.live(
            self.session, self.user_id, utcnow()
        )
        return {"memories": [memory_out(row) for row in rows]}


class UpdateTutorMemoryService:
    """Change a memory's words, or keep it for another 180 days."""

    def __init__(
        self,
        session: AsyncSession,
        user_id: str,
        memory_id: str,
        *,
        text: str | None = None,
        renew: bool = False,
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.memory_id = memory_id
        self.text = text
        self.renew = renew

    async def process(self) -> dict:
        memory = await _mine(self.session, self.user_id, self.memory_id)
        if self.text is not None:
            memory.text = checked(self.text)
        if self.renew:
            memory.expires_at = utcnow() + timedelta(days=KEEP_DAYS)
        memory.updated_at = utcnow()
        await self.session.flush()
        return memory_out(memory)


class DeleteTutorMemoryService:
    def __init__(self, session: AsyncSession, user_id: str, memory_id: str) -> None:
        self.session = session
        self.user_id = user_id
        self.memory_id = memory_id

    async def process(self) -> dict:
        memory = await _mine(self.session, self.user_id, self.memory_id)
        await tutor_memories_repository.remove(self.session, memory)
        await self.session.flush()
        return {"ok": True}
