"""Chat titles, written while the answer is being written."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import update

from app.core.logger import logger
from app.database.db import async_session

_WAIT_SECONDS = 3


def needs_title(title: str | None) -> bool:
    return (title or "").strip() in ("", "New chat")


class TitleWriter:
    """Writes a new chat's title beside the answer, so neither waits."""

    def __init__(
        self,
        model: type[Any],
        thread: Any,
        text: str,
        write: Callable[[str], Awaitable[str]],
    ) -> None:
        self._model = model
        self._thread_id = thread.id
        self._fallback = text[:60]
        self._task: asyncio.Future[str] | None = (
            asyncio.ensure_future(write(text)) if needs_title(thread.title) else None
        )

    async def finish(self) -> str | None:
        """Save the title and return it. None when the chat already had one."""
        task, self._task = self._task, None
        if task is None:
            return None
        try:
            title = await asyncio.wait_for(task, _WAIT_SECONDS)
        except Exception:
            title = self._fallback
        try:
            # Its own session: the run's may be in a failed transaction.
            async with async_session() as session:
                await session.execute(
                    update(self._model)
                    .where(self._model.id == self._thread_id)
                    .values(title=title)
                )
                await session.commit()
        except Exception:
            logger.exception("could not save the chat title")
            return None
        return title

    def cancel(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
