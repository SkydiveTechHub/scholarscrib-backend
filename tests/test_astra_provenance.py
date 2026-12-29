""" "How I got this": what each lookup says about itself."""

from __future__ import annotations

import json

import pytest
from langchain_core.messages import ToolMessage

from app.ai.admin.tools import ensure_admin_tools
from app.ai.admin.tools.registry import _SPECS as ADMIN
from app.ai.center_astra.tools import ensure_center_astra_tools
from app.ai.center_astra.tools.registry import _SPECS as CENTER
from app.ai.core.hitl import encode_proposal
from app.ai.core.provenance import _LABELS, describe
from app.ai.core.results import dumps, error_payload
from app.ai.core.stream_events import (
    ToolTracker,
    interpret_graph_event,
    partial_from_events,
)
from app.ai.tutor.tools import tutor_action_tools
from app.ai.tutor.tools.registry import _SPECS as TUTOR
from app.core.errors import ApiError

CUID = "clx1a2b3c4d5e6f7g8h9i0j1k"


def _said(data) -> ToolMessage:
    text = data if isinstance(data, str) else dumps(data)
    return ToolMessage(content=text, tool_call_id="1")


def test_every_lookup_has_a_label():
    ensure_admin_tools()
    ensure_center_astra_tools()
    tutor_action_tools()
    # A quiz is written, not looked up. The mastery tool always refuses.
    skip = {"create_quiz", "get_student_mastery"}
    reads = {
        name
        for specs in (ADMIN, CENTER, TUTOR)
        for name, spec in specs.items()
        if not spec.mutating
    }
    assert reads - skip <= set(_LABELS)


def test_a_cut_page_says_how_much_there_is():
    rows = [{"id": str(i)} for i in range(40)]
    source = describe(
        "search_students",
        {"query": "ada", "classLevel": "SS2", "page": 1, "tier": None, "status": "all"},
        _said({"students": rows, "pagination": {"total": 214}}),
    )
    assert source is not None
    assert (source["label"], source["rows"], source["total"]) == ("Students", 30, 214)
    assert source["filters"] == [
        {"label": "Search", "value": "ada"},
        {"label": "Class", "value": "SS2"},
    ]
    assert source["readAt"]


def test_ids_become_names_or_nothing():
    source = describe(
        "get_student",
        {"userId": CUID},
        _said({"id": CUID, "firstName": "Ada", "lastName": "Obi"}),
    )
    assert source is not None
    assert source["filters"] == [{"label": "For", "value": "Ada Obi"}]
    source = describe("search_students", {"query": CUID}, _said({"students": []}))
    assert source is not None
    assert CUID not in json.dumps(source)
    assert source["rows"] == 0


def test_sql_is_never_shown():
    source = describe("run_readonly_sql", {"query": "SELECT 1"}, _said("[(1,)]"))
    assert source is not None
    assert "SELECT" not in json.dumps(source)


@pytest.mark.parametrize(
    "output",
    [
        _said(error_payload(ApiError(404, "Student not found"))),
        _said(encode_proposal({"tool": "x", "args": {}, "summary": "s"})),
        ToolMessage(content="boom", tool_call_id="1", status="error"),
    ],
)
def test_failures_and_proposals_are_not_sources(output):
    assert describe("get_student", {}, output) is None


def test_the_source_survives_a_saved_and_a_broken_reply():
    tools = ToolTracker()
    start = {"event": "on_tool_start", "name": "list_groups", "run_id": "r"}
    end = {
        **start,
        "event": "on_tool_end",
        "data": {"input": {}, "output": _said({"groups": [{"id": "g"}]})},
    }
    interpret_graph_event(start, tools)
    frames = interpret_graph_event(end, tools)
    saved = tools.snapshot()
    assert saved[0]["source"]["rows"] == 1
    _, rebuilt = partial_from_events([{"event": k, "data": d} for k, d in frames])
    assert rebuilt == saved


def test_a_list_inside_one_record_is_not_the_rows_read():
    record = {"firstName": "Ada", "lastName": "Obi", "examTargets": []}
    source = describe("get_student", {"userId": "u1"}, json.dumps(record))
    assert source is not None
    assert "rows" not in source and "total" not in source
