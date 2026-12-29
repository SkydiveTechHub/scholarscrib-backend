"""Cancel tokens for in-flight tutor SSE streams.

In-process registry for same-worker cancel; Upstash Redis so a stop request
on another worker can still interrupt the stream.
"""

from __future__ import annotations

import asyncio
import threading

import httpx

from app.core.config import settings

_TTL_ACTIVE = 15 * 60
_TTL_CANCEL = 2 * 60
_REDIS_TIMEOUT = 0.8
_REDIS_CHECK_EVERY = 0.5

_lock = threading.Lock()
_active: dict[str, str] = {}  # thread_id -> stream_id
_cancelled: set[str] = set()  # "thread_id:stream_id" or "thread_id:*"


def _active_key(thread_id: str) -> str:
    return f"tutor:stream:active:{thread_id}"


def _cancel_key(thread_id: str) -> str:
    return f"tutor:stream:cancel:{thread_id}"


def _redis_cmd(*args: object) -> object | None:
    url = settings.upstash_redis_rest_url
    token = settings.upstash_redis_rest_token
    if not url or not token:
        return None
    try:
        response = httpx.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=list(args),
            timeout=_REDIS_TIMEOUT,
        )
        response.raise_for_status()
        return response.json().get("result")
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return None


def begin_stream(thread_id: str, stream_id: str) -> None:
    with _lock:
        _active[thread_id] = stream_id
        _cancelled.discard(f"{thread_id}:*")
        _cancelled.discard(f"{thread_id}:{stream_id}")


def end_stream(thread_id: str, stream_id: str) -> None:
    with _lock:
        if _active.get(thread_id) == stream_id:
            _active.pop(thread_id, None)
        _cancelled.discard(f"{thread_id}:{stream_id}")
        _cancelled.discard(f"{thread_id}:*")


async def watch_for_stop(thread_id: str, stream_id: str) -> None:
    """Listen for a stop pressed on another worker until cancelled.

    Runs beside the reply and off the event loop, so checking never delays it.
    """
    if not (settings.upstash_redis_rest_url and settings.upstash_redis_rest_token):
        return
    try:
        await asyncio.to_thread(_announce, thread_id, stream_id)
        while not should_stop(thread_id, stream_id):
            await asyncio.sleep(_REDIS_CHECK_EVERY)
            flag = await asyncio.to_thread(_redis_cmd, "GET", _cancel_key(thread_id))
            if flag is not None and str(flag) in ("*", stream_id):
                with _lock:
                    _cancelled.add(f"{thread_id}:{stream_id}")
    finally:
        # Not awaited: the reply is already finished.
        asyncio.get_running_loop().run_in_executor(
            None, _withdraw, thread_id, stream_id
        )


def _announce(thread_id: str, stream_id: str) -> None:
    _redis_cmd("SET", _active_key(thread_id), stream_id, "EX", _TTL_ACTIVE)
    _redis_cmd("DEL", _cancel_key(thread_id))


def _withdraw(thread_id: str, stream_id: str) -> None:
    current = _redis_cmd("GET", _active_key(thread_id))
    if current is not None and str(current) != stream_id:
        # A newer reply in this chat owns both keys now.
        return
    _redis_cmd("DEL", _active_key(thread_id))
    _redis_cmd("DEL", _cancel_key(thread_id))


def request_stop(thread_id: str, stream_id: str | None = None) -> dict:
    """Mark the active stream for this thread as cancelled.

    Returns whether a cancel signal was recorded and which stream id was targeted.
    """
    with _lock:
        active = _active.get(thread_id)
    if stream_id is None:
        remote_active = _redis_cmd("GET", _active_key(thread_id))
        target = active or (str(remote_active) if remote_active else None)
        token = f"{thread_id}:*"
    else:
        target = stream_id
        token = f"{thread_id}:{stream_id}"

    with _lock:
        _cancelled.add(token)

    _redis_cmd(
        "SET",
        _cancel_key(thread_id),
        stream_id or "*",
        "EX",
        _TTL_CANCEL,
    )
    return {
        "ok": True,
        "cancelled": True,
        "streamId": target,
    }


def should_stop(thread_id: str, stream_id: str) -> bool:
    """Whether a stop was asked for. Never leaves the process."""
    with _lock:
        return (
            f"{thread_id}:{stream_id}" in _cancelled or f"{thread_id}:*" in _cancelled
        )


def reset_for_tests() -> None:
    with _lock:
        _active.clear()
        _cancelled.clear()
