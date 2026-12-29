"""One reply or approval at a time per chat, and a claim is always let go."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.admin import service as admin_service
from app.ai.center_astra import service as center_service
from app.ai.core import claims
from app.ai.core.claims import Claim, active_run, held_thread, is_busy, run_active
from app.ai.core.runs import AgentRun, RunHub, RunLog
from app.ai.tutor import service as tutor_service
from app.core.timeutil import utcnow


def test_a_running_reply_makes_the_chat_busy():
    hub = RunHub()
    assert is_busy(hub, "t", active_run("elsewhere"))
    hub.create("u", "t", "here")
    assert is_busy(hub, "t", None)


def test_a_finished_waiting_or_dead_run_does_not():
    hub = RunHub()
    old = (utcnow() - timedelta(minutes=5)).isoformat()
    assert not is_busy(hub, "t", None)
    assert not is_busy(hub, "t", {**active_run("r"), "status": "finished"})
    assert not is_busy(hub, "t", {**active_run("r"), "status": "paused"})
    assert not is_busy(hub, "t", {**active_run("r"), "beat": old})
    run = hub.create("u", "t", "r")
    run.status = "finished"
    # The row still says running while its events are kept for a rejoin.
    assert not is_busy(hub, "t", active_run("r"))


async def test_a_reply_is_marked_finished_once_done_is_logged():
    run = AgentRun("r", "u", "t")
    log = RunLog("t", run)
    assert log._active()["status"] == "running"
    await run.publish("done", {"ok": True})
    assert log._active()["status"] == "finished"


@pytest.fixture
def claim(monkeypatch):
    held = SimpleNamespace(run_id="r", release=AsyncMock(), restore=AsyncMock())
    monkeypatch.setattr(claims, "claim_thread", AsyncMock(return_value=held))
    return held


MODEL = SimpleNamespace(__tablename__="ChatThread")


async def test_work_is_saved_before_the_chat_is_let_go(claim):
    order = []
    session = AsyncMock()
    session.commit.side_effect = lambda: order.append("commit")
    claim.release.side_effect = lambda: order.append("release")
    async with held_thread(session, RunHub(), MODEL, "t"):  # type: ignore[arg-type]
        pass
    assert order == ["commit", "release"]


async def test_failed_work_is_undone_and_the_card_comes_back(claim):
    session = AsyncMock()
    with pytest.raises(RuntimeError):
        async with held_thread(session, RunHub(), MODEL, "t"):  # type: ignore[arg-type]
            raise RuntimeError
    session.rollback.assert_awaited_once()
    session.commit.assert_not_awaited()
    claim.restore.assert_awaited_once()


async def test_only_a_waiting_change_is_put_back(monkeypatch):
    written = []

    async def write(self, run, events):
        written.append((run, events))

    monkeypatch.setattr(Claim, "_write", write)
    waiting = {"runId": "old", "status": "paused"}
    await Claim(MODEL, "t", "r", waiting, [1]).restore()  # type: ignore[arg-type]
    await Claim(MODEL, "t", "r", active_run("dead"), [1]).restore()  # type: ignore[arg-type]
    assert written == [(waiting, [1]), (None, None)]


@pytest.mark.parametrize(
    ("service", "stream", "ids"),
    [
        (admin_service, "stream_resume_admin_astra_action", ("a", "t")),
        (center_service, "stream_resume_center_astra_action", ("u", "c", "t")),
        (tutor_service, "stream_resume_tutor_action", ("u", "t")),
    ],
)
async def test_the_approval_that_loses_a_race_is_told_so(
    monkeypatch, service, stream, ids
):
    monkeypatch.setattr(service, "require_rag", lambda: None, raising=False)
    monkeypatch.setattr(
        service, "_owned_thread", AsyncMock(return_value=SimpleNamespace(id="t"))
    )

    def refuse(*_args):
        raise run_active()

    monkeypatch.setattr(service, "held_thread", refuse)
    body = SimpleNamespace(actionId="x", approved=True, args=None)
    events = [e async for e in getattr(service, stream)(*ids, body)]
    assert events == [
        {
            "event": "done",
            "data": {"ok": False, "cancelled": False, "code": "RUN_ACTIVE"},
        }
    ]
