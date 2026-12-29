"""Record what each Astra run cost and how it ended.

``record_run`` wraps a run. Code inside it reaches the record through
``current_record()``, so graph nodes need no extra argument. No message text,
tool input, tool output or error text is kept, and a record that cannot be
saved never affects the reply.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.tracers.context import register_configure_hook
from langgraph.errors import GraphRecursionError

from app.core.errors import ApiError
from app.core.ids import cuid
from app.core.logger import logger
from app.database.db import async_session
from app.database.models.astra_run import AstraRun
from app.database.repositories.astra_run import astra_runs_repository

_SAVE_TIMEOUT_SECONDS = 5
_MAX_TOOL_CALLS = 100


class RunRecord(UsageMetadataCallbackHandler):
    """Collects one run's tokens and tool calls from LangChain callbacks."""

    def __init__(self) -> None:
        super().__init__()
        self.thread_id: str | None = None
        self.status: str | None = None
        self.error_code: str | None = None
        self.prompt_hash: str | None = None
        self.first_token_ms: int | None = None
        self.duration_ms = 0
        self.unverified = False
        # Time spent in lookups, which has a limit (see ``tool_calls``).
        self.tool_seconds = 0.0
        self.tool_calls: list[dict[str, Any]] = []
        self._began = time.perf_counter()
        self._open: dict[Any, tuple[str, float]] = {}
        self._tools_lock = threading.Lock()

    def _elapsed(self) -> int:
        return int((time.perf_counter() - self._began) * 1000)

    def first_token(self) -> None:
        """The first words of the answer reached the user."""
        if self.first_token_ms is None:
            self.first_token_ms = self._elapsed()

    def note_prompt(self, text: str) -> None:
        """Remember which instructions were used, as a hash. Leave out anything
        about the person."""
        self.prompt_hash = hashlib.sha256(text.encode()).hexdigest()[:16]

    def finish(self, status: str, error_code: str | None = None) -> None:
        """Set the outcome and stop the clock. Only the first call counts."""
        if self.status is None:
            self.status = status
            self.error_code = error_code
            self.duration_ms = self._elapsed()

    def fail(self, error: BaseException) -> None:
        self.finish("failed", failure_code(error))

    def on_tool_start(
        self, serialized: Any, input_str: str, *, run_id: Any, **kwargs: Any
    ) -> None:
        name = kwargs.get("name") or (serialized or {}).get("name") or "tool"
        with self._tools_lock:
            self._open[run_id] = (str(name), time.perf_counter())

    def on_tool_end(self, output: Any, *, run_id: Any, **kwargs: Any) -> None:
        failed = getattr(output, "status", None) == "error"
        self._close_tool(run_id, "failed" if failed else "done")

    def on_tool_error(self, error: BaseException, *, run_id: Any, **_: Any) -> None:
        self._close_tool(run_id, "failed")

    def _close_tool(self, run_id: Any, status: str) -> None:
        with self._tools_lock:
            opened = self._open.pop(run_id, None)
            if opened is None or len(self.tool_calls) >= _MAX_TOOL_CALLS:
                return
            name, began = opened
            ms = int((time.perf_counter() - began) * 1000)
            self.tool_calls.append({"name": name, "status": status, "ms": ms})

    def as_row(self, *, run_id: str, surface: str, kind: str) -> AstraRun:
        usage = list(self.usage_metadata.values())
        return AstraRun(
            id=run_id,
            surface=surface,
            kind=kind,
            thread_id=self.thread_id,
            status=self.status,
            error_code=self.error_code,
            models=sorted(self.usage_metadata),
            input_tokens=sum(u["input_tokens"] for u in usage),
            output_tokens=sum(u["output_tokens"] for u in usage),
            cached_tokens=sum(
                (u.get("input_token_details") or {}).get("cache_read") or 0
                for u in usage
            ),
            first_token_ms=self.first_token_ms,
            duration_ms=self.duration_ms,
            prompt_hash=self.prompt_hash,
            tool_calls=self.tool_calls,
            unverified=self.unverified,
        )


# Registered once. LangChain's get_usage_metadata_callback() registers a new
# hook on every call and never removes it, which would grow with each run.
_current: ContextVar[RunRecord | None] = ContextVar("astra_run_record", default=None)
register_configure_hook(_current, inheritable=True)


def current_record() -> RunRecord:
    """The record of the run in progress, or a throwaway one outside a run."""
    return _current.get() or RunRecord()


def failure_code(error: BaseException) -> str:
    """Why a run failed, in the words the apps know."""
    if isinstance(error, GraphRecursionError):
        return "RECURSION_LIMIT"
    if isinstance(error, TimeoutError):
        return "TIMEOUT"
    if isinstance(error, ApiError):
        settled = "ACTION_SETTLED" if error.status_code == 409 else "RUN_FAILED"
        return str(error.payload.get("code") or settled)
    return "RUN_FAILED"


async def save_row(row: AstraRun) -> None:
    try:
        async with asyncio.timeout(_SAVE_TIMEOUT_SECONDS), async_session() as session:
            await astra_runs_repository.add(session, row, flush=True)
            await session.commit()
    except Exception:
        logger.exception("could not save the astra run record")


_save = save_row


@asynccontextmanager
async def record_run(
    surface: str,
    kind: str,
    *,
    thread_id: str | None = None,
    run_id: str | None = None,
) -> AsyncIterator[RunRecord]:
    record = RunRecord()
    record.thread_id = thread_id
    token = _current.set(record)
    refused = False
    try:
        yield record
        record.finish("completed")
    except ApiError:
        # Turned away before any work, such as "no action waiting".
        refused = record.status is None
        raise
    except Exception as exc:
        record.fail(exc)
        raise
    except BaseException:
        record.finish("aborted")
        raise
    finally:
        _current.reset(token)
        if not refused:
            row = record.as_row(run_id=run_id or cuid(), surface=surface, kind=kind)
            await _save(row)


def record_call[**P, T](
    surface: str, kind: str
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Record ``fn(session, thread, ...)`` as one run."""

    def wrap(fn: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        @functools.wraps(fn)
        async def inner(*args: P.args, **kwargs: P.kwargs) -> T:
            thread: Any = args[1]
            async with record_run(surface, kind, thread_id=thread.id):
                return await fn(*args, **kwargs)

        return inner

    return wrap


def record_stream[**P](
    surface: str,
) -> Callable[[Callable[P, Awaitable[None]]], Callable[P, Coroutine[Any, Any, None]]]:
    """Record a streamed run, ``fn(run, ...)``, under the run's own id."""

    def wrap(
        fn: Callable[P, Awaitable[None]],
    ) -> Callable[P, Coroutine[Any, Any, None]]:
        @functools.wraps(fn)
        async def inner(*args: P.args, **kwargs: P.kwargs) -> None:
            run: Any = args[0]
            async with record_run(
                surface, "message", thread_id=run.thread_id, run_id=run.run_id
            ) as record:
                try:
                    await fn(*args, **kwargs)
                finally:
                    # A new chat gets its thread id during the run.
                    record.thread_id = run.thread_id

        return inner

    return wrap
