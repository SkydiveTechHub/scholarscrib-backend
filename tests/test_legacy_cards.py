"""Chats saved before A2UI keep their cards, converted when a message is read."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

from app.ai.core.genui.legacy import legacy_ui_to_a2ui
from app.ai.tutor.service import _message_out

WORKED = {
    "id": "ui_1",
    "component": "worked_example",
    "props": {"problem": "Find x: x + 2 = 5", "steps": ["Subtract 2", "x = 3"]},
}
PRACTICE = {
    "id": "ui_2",
    "component": "practice_question",
    "props": {"prompt": "2 + 2?", "choices": ["3", "4"]},
}


def _components(messages: list[dict]) -> dict[str, list[dict]]:
    return {
        m["createSurface"]["surfaceId"]: m["createSurface"]["components"]
        for m in messages
    }


def test_old_cards_become_surfaces_the_client_already_renders():
    surfaces = _components(legacy_ui_to_a2ui([WORKED, PRACTICE]))
    assert set(surfaces) == {"legacy_1", "legacy_2"}
    worked = next(c for c in surfaces["legacy_1"] if c["component"] == "WorkedExample")
    assert worked["steps"] == ["Subtract 2", "x = 3"]
    practice = next(
        c for c in surfaces["legacy_2"] if c["component"] == "PracticeQuestion"
    )
    assert practice["choices"] == ["3", "4"]


def test_unknown_or_broken_old_cards_are_skipped_not_fatal():
    broken = [
        {"component": "html_blob", "props": {"html": "<p>x</p>"}},
        {"component": "worked_example", "props": {"problem": "x"}},  # no steps
        {"component": "worked_example", "props": "nope"},
        "garbage",
        None,
        PRACTICE,
    ]
    surfaces = _components(legacy_ui_to_a2ui(broken))
    assert list(surfaces) == ["legacy_6"]
    assert legacy_ui_to_a2ui(None) == [] and legacy_ui_to_a2ui({}) == []


def test_no_answer_can_ride_along_from_an_old_card():
    tainted = {
        "component": "practice_question",
        "props": {"prompt": "2 + 2?", "choices": ["3", "4"], "answer": "4"},
    }
    dumped = json.dumps(legacy_ui_to_a2ui([tainted]))
    assert "answer" not in dumped.lower().replace("practice", "")


def _message(ui, a2ui):
    return SimpleNamespace(
        id="m1",
        role="assistant",
        content="Here you go.",
        grounded_on=None,
        ui=ui,
        a2ui=a2ui,
        tools=None,
        created_at=datetime(2026, 11, 25, tzinfo=UTC),
    )


def test_an_old_message_is_served_with_its_cards_as_a2ui():
    out = _message_out(_message([WORKED], None))
    assert [m["createSurface"]["surfaceId"] for m in out["a2ui"]] == ["legacy_1"]
    assert "ui" not in out


def test_a_new_message_is_not_overwritten_by_the_old_column():
    surface = [{"version": "1.0", "createSurface": {"surfaceId": "ui"}}]
    assert _message_out(_message([WORKED], surface))["a2ui"] == surface


def test_a_plain_message_has_no_surfaces():
    assert _message_out(_message(None, None))["a2ui"] == []


def test_the_documented_message_schema_has_a2ui_and_no_ui():
    from app.api.responses import TutorMessageOut

    fields = set(TutorMessageOut.model_fields)
    assert "a2ui" in fields and "ui" not in fields
    served = TutorMessageOut(**_message_out(_message([WORKED], None))).model_dump()
    assert "ui" not in served
    assert served["a2ui"] and "createSurface" in served["a2ui"][0]
