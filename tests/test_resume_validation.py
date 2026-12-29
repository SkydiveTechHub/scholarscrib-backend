"""A streaming approval is checked before the response starts.

Once an SSE response has begun its status cannot change, so a bad payload used
to cut the stream. Each Astra now rejects it with a normal HTTP error first.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.ai.admin import service as admin_service
from app.ai.center_astra import service as center_service
from app.ai.tutor import service as tutor_service
from app.core.errors import ApiError

PENDING = {"actionId": "act1", "tool": "t", "args": {}, "summary": "s"}


class _Graph:
    async def aget_state(self, config):
        return SimpleNamespace(config=config)


def _body(action_id="act1", approved=True, args=None):
    return SimpleNamespace(actionId=action_id, approved=approved, args=args)


CASES = [
    ("tutor", tutor_service, "get_tutor_graph", ("u1", "t1")),
    ("admin", admin_service, "get_admin_graph", ("a1", "t1")),
    ("center", center_service, "get_center_astra_graph", ("tutor1", "c1", "t1")),
]


def _arrange(monkeypatch, module, graph_name, pending, resume=None):
    thread = SimpleNamespace(id="t1", active_run=None)

    async def owned(*args, **kwargs):
        return thread

    monkeypatch.setattr(module, "_owned_thread", owned)
    monkeypatch.setattr(module, graph_name, lambda **kw: _Graph())
    monkeypatch.setattr(module, "_graph_config", lambda t: {"thread": t.id})
    monkeypatch.setattr(module, "_interrupt_value", lambda snapshot: pending)
    calls = []

    def fake_resume(pending_, approved, args):
        calls.append((approved, args))
        if resume is not None:
            raise resume
        return {}

    monkeypatch.setattr(module, "resume_command", fake_resume)
    return calls


@pytest.mark.parametrize("name,module,graph,ids", CASES)
async def test_a_good_resume_passes_and_is_checked_with_the_given_edit(
    monkeypatch, name, module, graph, ids
):
    calls = _arrange(monkeypatch, module, graph, PENDING)
    await module.validate_resume(None, *ids, _body(args={"reason": "x"}))
    assert calls == [(True, {"reason": "x"})]


@pytest.mark.parametrize("name,module,graph,ids", CASES)
async def test_nothing_waiting_is_a_409(monkeypatch, name, module, graph, ids):
    _arrange(monkeypatch, module, graph, None)
    with pytest.raises(ApiError) as caught:
        await module.validate_resume(None, *ids, _body())
    assert caught.value.status_code == 409


@pytest.mark.parametrize("name,module,graph,ids", CASES)
async def test_a_stale_action_id_is_a_409(monkeypatch, name, module, graph, ids):
    _arrange(monkeypatch, module, graph, PENDING)
    with pytest.raises(ApiError) as caught:
        await module.validate_resume(None, *ids, _body(action_id="old"))
    assert caught.value.status_code == 409


@pytest.mark.parametrize("name,module,graph,ids", CASES)
async def test_a_bad_edit_is_a_400_before_any_stream_starts(
    monkeypatch, name, module, graph, ids
):
    _arrange(monkeypatch, module, graph, PENDING, resume=ApiError(400, "bad value"))
    with pytest.raises(ApiError) as caught:
        await module.validate_resume(None, *ids, _body(args={"x": "?"}))
    assert caught.value.status_code == 400
