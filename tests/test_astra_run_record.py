"""The run record: what a run cost and how it ended, with no message text."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.errors import GraphRecursionError

from app.ai.core import run_record
from app.ai.core.run_record import current_record, record_call, record_run
from app.core.errors import ApiError


@pytest.fixture
def saved(monkeypatch):
    rows = []

    async def keep(row):
        rows.append(row)

    monkeypatch.setattr(run_record, "_save", keep)
    return rows


def _model(name="m-1"):
    reply = AIMessage(
        content="secret reply",
        response_metadata={"model_name": name},
        usage_metadata={
            "input_tokens": 100,
            "output_tokens": 7,
            "total_tokens": 107,
            "input_token_details": {"cache_read": 60},
        },
    )
    return GenericFakeChatModel(messages=iter([reply, reply]))


@tool
def count_things(n: int) -> str:
    """Count."""
    if n < 0:
        raise ValueError("private detail")
    return "secret output"


async def test_a_run_adds_up_tokens_and_tools_without_text(saved):
    async with record_run("admin", "message", thread_id="t1", run_id="r1"):
        model = _model()
        model.invoke("secret question")
        await model.ainvoke("secret question")
        await count_things.ainvoke({"n": 1})
        with pytest.raises(ValueError):
            await count_things.ainvoke({"n": -1})
        current_record().note_prompt("You are Astra")
        current_record().first_token()
    (row,) = saved
    assert (row.id, row.surface, row.kind, row.thread_id) == (
        "r1",
        "admin",
        "message",
        "t1",
    )
    assert (row.input_tokens, row.output_tokens, row.cached_tokens) == (200, 14, 120)
    assert row.models == ["m-1"]
    assert [(t["name"], t["status"]) for t in row.tool_calls] == [
        ("count_things", "done"),
        ("count_things", "failed"),
    ]
    assert all(t["ms"] >= 0 for t in row.tool_calls)
    assert row.status == "completed"
    assert row.first_token_ms is not None
    assert row.prompt_hash and "Astra" not in row.prompt_hash
    held = str({k: v for k, v in vars(row).items() if not k.startswith("_sa")})
    assert "secret" not in held and "private" not in held


async def test_two_runs_at_once_do_not_share_tokens(saved):
    async def one(run_id, calls):
        async with record_run("tutor", "message", run_id=run_id):
            model = _model()
            for _ in range(calls):
                await model.ainvoke("x")
                await asyncio.sleep(0)

    await asyncio.gather(one("a", 1), one("b", 2))
    assert {r.id: r.input_tokens for r in saved} == {"a": 100, "b": 200}


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (GraphRecursionError("x"), "RECURSION_LIMIT"),
        (TimeoutError(), "TIMEOUT"),
        (RuntimeError("private"), "RUN_FAILED"),
    ],
)
async def test_a_failure_is_recorded_and_still_raised(saved, error, code):
    with pytest.raises(type(error)):
        async with record_run("center", "resume", thread_id="t"):
            raise error
    assert (saved[0].status, saved[0].error_code) == ("failed", code)


async def test_a_refused_request_is_not_a_run(saved):
    with pytest.raises(ApiError):
        async with record_run("center", "resume", thread_id="t"):
            raise ApiError(409, "No action waiting for approval")
    assert saved == []


async def test_a_cancelled_run_is_recorded_as_aborted(saved):
    async def work():
        async with record_run("admin", "message", thread_id="t"):
            await asyncio.sleep(10)

    task = asyncio.create_task(work())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert saved[0].status == "aborted"


async def test_the_first_outcome_sets_the_status_and_the_time(saved):
    async with record_run("admin", "message", thread_id="t"):
        record = current_record()
        record.finish("stopped")
        await asyncio.sleep(0.05)
        record.finish("failed")
    assert saved[0].status == "stopped"
    assert saved[0].duration_ms < 50


async def test_a_record_that_cannot_be_saved_does_not_break_the_reply(monkeypatch):
    def broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(run_record, "async_session", broken)
    monkeypatch.setattr(run_record, "_save", run_record.save_row)
    async with record_run("admin", "message", thread_id="t"):
        pass


async def test_outside_a_run_nothing_is_recorded(saved):
    current_record().first_token()
    current_record().finish("failed")
    assert saved == []


async def test_a_call_is_recorded_under_its_thread(saved):
    @record_call("tutor", "resume")
    async def work(session, thread, body):
        return body

    assert await work(None, SimpleNamespace(id="t9"), 5) == 5
    assert (saved[0].thread_id, saved[0].kind) == ("t9", "resume")
