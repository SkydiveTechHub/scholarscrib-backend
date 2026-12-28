"""Center mock-exam scope picker: question counts per class level and term."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import ApiError
from app.services.centers.assignments import GetMockScopeOptionsService


def _allow_staff(monkeypatch):
    load = AsyncMock(
        return_value=(
            SimpleNamespace(id="center-1"),
            SimpleNamespace(kind="OWNER", status="ACTIVE", user_id="tutor-1"),
        )
    )
    monkeypatch.setattr("app.services.centers.access.load_staff_center", load)
    return load


def _stub_options(monkeypatch):
    """Capture how the shared options service is built, without a database."""
    seen = {}

    class FakeOptions:
        def __init__(self, session, exam_type, track=None):
            seen["exam_type"] = exam_type
            seen["track"] = track

        async def process(self):
            return {"examType": seen["exam_type"], "subjects": []}

    monkeypatch.setattr(
        "app.services.centers.assignments.GetMockOptionsService", FakeOptions
    )
    return seen


async def test_no_exam_type_counts_every_board(monkeypatch):
    load = _allow_staff(monkeypatch)
    seen = _stub_options(monkeypatch)

    out = await GetMockScopeOptionsService(
        AsyncMock(), "tutor-1", "center-1", None
    ).process()

    assert out == {"examType": None, "subjects": []}
    assert seen["exam_type"] is None
    # A center can set any subject, so it must not be narrowed to a track.
    assert seen["track"] is None
    load.assert_awaited_once()


async def test_exam_type_is_normalised(monkeypatch):
    _allow_staff(monkeypatch)
    seen = _stub_options(monkeypatch)

    await GetMockScopeOptionsService(
        AsyncMock(), "tutor-1", "center-1", " jamb "
    ).process()

    assert seen["exam_type"] == "JAMB"


async def test_blank_exam_type_means_every_board(monkeypatch):
    _allow_staff(monkeypatch)
    seen = _stub_options(monkeypatch)

    await GetMockScopeOptionsService(AsyncMock(), "tutor-1", "center-1", "  ").process()

    assert seen["exam_type"] is None


async def test_unknown_exam_type_is_rejected(monkeypatch):
    _allow_staff(monkeypatch)
    _stub_options(monkeypatch)

    with pytest.raises(ApiError) as err:
        await GetMockScopeOptionsService(
            AsyncMock(), "tutor-1", "center-1", "SAT"
        ).process()

    assert err.value.status_code == 400


async def test_non_staff_cannot_read_options(monkeypatch):
    monkeypatch.setattr(
        "app.services.centers.access.load_staff_center",
        AsyncMock(side_effect=ApiError(404, "Center not found")),
    )
    seen = _stub_options(monkeypatch)

    with pytest.raises(ApiError):
        await GetMockScopeOptionsService(
            AsyncMock(), "tutor-2", "center-1", None
        ).process()

    # Access is checked before any counting happens.
    assert "exam_type" not in seen


def test_route_is_mounted_behind_tutor_auth():
    from fastapi.testclient import TestClient

    from app.database.db import db_session
    from main import app

    async def override_session():
        yield AsyncMock()

    app.dependency_overrides[db_session] = override_session
    try:
        client = TestClient(app, raise_server_exceptions=False)
        res = client.get("/center/api/centers/c1/mock-exam/options")
        assert res.status_code == 401
    finally:
        app.dependency_overrides.pop(db_session, None)
