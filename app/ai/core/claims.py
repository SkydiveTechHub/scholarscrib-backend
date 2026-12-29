"""One run at a time per chat.

A run claims its chat by writing ``activeRun`` while it holds the row's lock, so
of two requests that arrive together only one starts. A claim whose heartbeat
stopped can be taken over.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.core.runs import AgentRun, RunHub
from app.ai.core.stream_events import is_stale_run
from app.ai.core.streaming import beat_loop
from app.core.errors import ApiError
from app.core.ids import cuid
from app.core.timeutil import utcnow
from app.database.db import async_session


def run_active() -> ApiError:
    return ApiError(409, "A reply is still running", code="RUN_ACTIVE")


def active_run(run_id: str) -> dict[str, str]:
    return {"runId": run_id, "status": "running", "beat": utcnow().isoformat()}


def is_busy(hub: RunHub, thread_id: str, stored: Any) -> bool:
    live = hub.for_thread(thread_id)
    if live is not None and live.status == "running":
        return True
    if not isinstance(stored, dict) or stored.get("status") != "running":
        return False
    # Its events stay readable for a moment after it ends.
    local = hub.get(str(stored.get("runId")))
    if local is not None and local.status == "finished":
        return False
    return not is_stale_run(stored)


@dataclass(frozen=True)
class Claim:
    model: type[Any]
    thread_id: str
    run_id: str
    before: dict | None = None
    events_before: list | None = None

    async def _write(self, run: dict | None, events: list | None) -> None:
        async with async_session() as session:
            await session.execute(
                update(self.model)
                .where(
                    self.model.id == self.thread_id,
                    self.model.active_run["runId"].astext == self.run_id,
                )
                .values(active_run=run, run_events=events)
            )
            await session.commit()

    async def release(self) -> None:
        await self._write(None, None)

    async def restore(self) -> None:
        """Put back a change that is still waiting for approval."""
        waiting = (self.before or {}).get("status") == "paused"
        await self._write(
            self.before if waiting else None, self.events_before if waiting else None
        )


async def claim_thread(
    hub: RunHub, model: type[Any], thread_id: str, run_id: str
) -> Claim:
    """Take the chat for ``run_id``, or refuse with 409."""
    async with async_session() as session:
        row = (
            await session.execute(
                select(model.active_run, model.run_events)
                .where(model.id == thread_id)
                # Saved messages hold a key lock on the chat; do not wait for it.
                .with_for_update(key_share=True)
            )
        ).one_or_none()
        if row is None:
            raise ApiError(404, "Thread not found")
        if is_busy(hub, thread_id, row[0]):
            raise run_active()
        await session.execute(
            update(model)
            .where(model.id == thread_id)
            .values(active_run=active_run(run_id), run_events=None)
        )
        await session.commit()
    return Claim(model, thread_id, run_id, row[0], row[1])


@asynccontextmanager
async def held_thread(
    session: AsyncSession, hub: RunHub, model: type[Any], thread_id: str
) -> AsyncIterator[None]:
    """Hold the chat for work that is not streamed. ``session`` is committed
    before the chat is let go, or rolled back if the work fails."""
    claim = await claim_thread(hub, model, thread_id, cuid())
    run = AgentRun(claim.run_id, "", thread_id)
    beat = asyncio.create_task(
        beat_loop(thread_id, run, table=model.__tablename__, label="astra")
    )
    try:
        yield
        await session.commit()
    except BaseException:
        await session.rollback()
        await claim.restore()
        raise
    else:
        await claim.release()
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat
