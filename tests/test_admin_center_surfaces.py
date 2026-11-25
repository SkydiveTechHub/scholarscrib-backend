"""Cards for the admin and center Astras, built from their read tools."""

from __future__ import annotations

import json

import pytest

from app.ai.admin.surfaces import admin_surface_for_tool
from app.ai.center_astra.surfaces import center_surface_for_tool
from app.ai.core.genui.stream import ToolSurfaces


def _parts(messages: list[dict]) -> dict[str, dict]:
    assert len(messages) == 1
    return {c["id"]: c for c in messages[0]["createSurface"]["components"]}


def _admin(name: str, data: dict) -> dict[str, dict]:
    return _parts(admin_surface_for_tool(name, json.dumps(data)))


def _center(name: str, data: dict) -> dict[str, dict]:
    return _parts(center_surface_for_tool(name, json.dumps(data)))


def test_student_search_is_a_table_with_the_full_count():
    parts = _admin(
        "search_students",
        {
            "students": [
                {
                    "firstName": "Ada",
                    "lastName": "Obi",
                    "email": "ada@x.com",
                    "classLevel": "SS2",
                    "tier": "PREMIUM",
                    "isActive": True,
                    "lastActiveAt": "2026-11-20T10:00:00+00:00",
                    "phone": "0800",
                },
                {"email": "bo@x.com", "isActive": False},
            ],
            "pagination": {"page": 1, "pageSize": 20, "total": 87},
        },
    )
    table = parts["students"]
    assert table["total"] == 87
    assert table["rows"][0] == [
        "Ada Obi",
        "ada@x.com",
        "SS2",
        "PREMIUM",
        "Active",
        "2026-11-20",
    ]
    assert table["rows"][1][0] == "bo@x.com" and table["rows"][1][4] == "Suspended"
    assert "phone" not in json.dumps(table)


def test_question_table_never_carries_answers():
    parts = _admin(
        "list_questions",
        {
            "questions": [
                {
                    "examType": "WAEC",
                    "examYear": 2024,
                    "questionNumber": 3,
                    "questionType": "MCQ",
                    "difficulty": "EASY",
                    "marks": 1,
                    "questionText": "What is 2 + 2?",
                    "correctAnswer": "SECRET-ANSWER",
                    "explanation": "SECRET-WHY",
                }
            ],
            "pagination": {"total": 1},
        },
    )
    dumped = json.dumps(parts)
    assert "SECRET" not in dumped
    assert parts["questions"]["rows"][0][-1] == "What is 2 + 2?"


def test_admin_charts_and_stats():
    standings = _admin(
        "get_student_topic_standings",
        {"topics": [{"title": "Algebra", "subjectName": "Maths", "mastery": 82}]},
    )
    assert standings["topics"]["items"] == [
        {"label": "Algebra (Maths)", "percent": 82.0}
    ]
    impact = _admin(
        "get_student_deletion_impact",
        {"impact": {"assessment_attempts": 12, "flashcard_decks": 3}},
    )
    assert impact["impact"]["items"][0] == {
        "label": "Assessment attempts",
        "value": 12.0,
    }
    stats = _admin("admin_stats", {"students": 120, "questions": 900, "attempts": 5000})
    assert [stats[k]["value"] for k in ("students", "questions", "attempts")] == [
        "120",
        "900",
        "5000",
    ]
    analytics = _admin(
        "admin_analytics",
        {
            "signupsByMonth": [
                {"month": "2026-10", "n": 40},
                {"month": "2026-11", "n": 55},
            ],
            "funnel": {"signedUp": 100, "practised": 60, "assessed": 30, "paid": 8},
        },
    )
    assert [i["label"] for i in analytics["signups"]["items"]] == ["2026-10", "2026-11"]
    assert analytics["funnel"]["items"][3] == {"label": "Paid", "value": 8.0}
    coverage = _admin(
        "question_coverage",
        {"subjects": [{"name": "Maths", "code": "MTH", "total": 40}]},
    )
    assert coverage["coverage"]["items"][0]["label"] == "Maths (MTH)"


def test_audit_log_and_jobs_tables():
    audit = _admin(
        "audit_log",
        {
            "entries": [
                {
                    "createdAt": "2026-11-24T08:00:00",
                    "action": "STUDENT_SUSPEND",
                    "entity": "User",
                    "summary": "Suspended Ada",
                }
            ],
            "pagination": {"total": 200},
        },
    )
    assert audit["audit"]["rows"][0][:2] == ["2026-11-24", "STUDENT_SUSPEND"]
    assert audit["audit"]["total"] == 200
    jobs = _admin(
        "list_rag_jobs",
        {"jobs": [{"source": "lesson", "status": "done", "chunks": 14, "error": None}]},
    )
    assert jobs["jobs"]["rows"][0][1:3] == ["done", "14"]


def test_center_results_cards():
    overview = _center(
        "assignment_overview",
        {
            "counts": {
                "notStarted": 4,
                "inProgress": 2,
                "submitted": 20,
                "late": 1,
                "overdue": 3,
            },
            "scores": {
                "average": 71.5,
                "median": 74,
                "distribution": [{"band": "70-79", "count": 9}],
            },
        },
    )
    assert overview["average"]["value"] == "71.5%"
    assert overview["median"]["value"] == "74%"
    assert overview["status"]["items"][2] == {"label": "Submitted", "value": 20.0}
    assert overview["scores"]["items"] == [{"label": "70-79", "value": 9.0}]
    rows = _center(
        "assignment_student_rows",
        {
            "students": [
                {
                    "name": "Ada Obi",
                    "classLevel": "SS2",
                    "status": "not_started",
                    "score": None,
                    "grade": None,
                    "timeSpentSeconds": 0,
                },
                {
                    "name": "Bo",
                    "status": "submitted",
                    "score": 88,
                    "grade": "A",
                    "timeSpentSeconds": 1500,
                },
            ]
        },
    )
    assert rows["students"]["rows"][0][2:] == ["not started", "-", "-", "-"]
    assert rows["students"]["rows"][1][3:] == ["88%", "A", "25 min"]


def test_center_item_analysis_roster_and_scoped_detail():
    items = _center(
        "assignment_item_analysis",
        {
            "items": [
                {"questionText": "Hard one", "percentCorrect": 20},
                {"questionText": "No data", "percentCorrect": None},
            ]
        },
    )
    assert items["items"]["items"] == [
        {"label": "Hard one", "value": 20.0, "display": "20%"}
    ]
    roster = _center(
        "list_roster",
        {
            "members": [
                {
                    "firstName": "Ada",
                    "kind": "STUDENT",
                    "status": "ACTIVE",
                    "joinedAt": "2026-09-01T00:00:00",
                    "image": "https://x/y.png",
                }
            ],
            "activeCount": 12,
            "activeLimit": 30,
        },
    )
    assert roster["active"]["value"] == "12 of 30"
    assert "x/y.png" not in json.dumps(roster)
    detail = _center(
        "student_scoped_detail",
        {
            "history": [
                {
                    "title": "Quiz 1",
                    "score": 80,
                    "grade": "A",
                    "submittedAt": "2026-10-02",
                }
            ],
            "topicBreakdown": [
                {"topicTitle": "Algebra", "accuracy": 75},
                {"topicTitle": "Thin", "accuracy": None, "evidenceLevel": "THIN"},
            ],
        },
    )
    assert detail["topics"]["items"] == [
        {"label": "Algebra", "value": 75.0, "display": "75%"}
    ]
    assert detail["history"]["rows"][0][2] == "80%"


@pytest.mark.parametrize(
    "fn,name,output",
    [
        (
            admin_surface_for_tool,
            "search_students",
            '{"truncated": true, "preview": "x"}',
        ),
        (admin_surface_for_tool, "search_students", '{"ok": false, "error": "no"}'),
        (admin_surface_for_tool, "search_students", "garbage"),
        (admin_surface_for_tool, "search_students", '{"students": []}'),
        (admin_surface_for_tool, "get_question", '{"id": "q"}'),
        (admin_surface_for_tool, "unknown", "{}"),
        (center_surface_for_tool, "get_student_mastery", '{"anything": 1}'),
        (center_surface_for_tool, "list_roster", '{"error": "x"}'),
        (center_surface_for_tool, "assignment_item_analysis", '{"items": []}'),
    ],
)
def test_no_data_or_unsafe_tools_draw_nothing(fn, name, output):
    assert fn(name, output) == []


async def test_observer_emits_each_card_once_and_only_when_enabled():
    payload = json.dumps({"students": 5, "questions": 9, "attempts": 3})
    event = {"event": "on_tool_end", "name": "admin_stats", "data": {"output": payload}}
    sent: list[tuple[str, dict]] = []

    async def emit(kind: str, data: dict, **_):
        sent.append((kind, data))

    on = ToolSurfaces(True, admin_surface_for_tool)
    await on.observe({"event": "on_chain_start", "name": "x"}, emit)
    await on.observe(event, emit)
    await on.observe(event, emit)  # the same tool twice must not repeat the card
    assert [kind for kind, _ in sent] == ["a2ui"]
    assert on.saved() == on.messages and len(on.messages) == 1

    sent.clear()
    off = ToolSurfaces(False, admin_surface_for_tool)
    await off.observe(event, emit)
    assert sent == [] and off.saved() is None


def test_roster_active_stat_handles_a_plan_with_no_limit():
    """Paid plans report ``activeLimit: null``; the card must still show the count."""
    parts = _center(
        "list_roster",
        {
            "members": [{"firstName": "Ada", "kind": "STUDENT", "status": "ACTIVE"}],
            "activeCount": 6,
            "activeLimit": None,
            "plan": "PRO",
        },
    )
    assert parts["active"]["value"] == "6"
    assert parts["active"]["hint"] == "No limit on your plan"


def test_card_guidance_is_added_only_while_the_cards_are_on(monkeypatch):
    """Text and card must not repeat each other, but only when there is a card."""
    from app.ai.admin import graph as admin_graph
    from app.ai.center_astra import graph as center_graph

    for graph, flag in (
        (admin_graph, "ai_admin_astra_a2ui_enabled"),
        (center_graph, "ai_center_astra_a2ui_enabled"),
    ):
        monkeypatch.setattr(graph.settings, flag, True)
        on = graph._action_prompt("students")
        monkeypatch.setattr(graph.settings, flag, False)
        off = graph._action_prompt("students")
        assert "must NOT contain names, rows" in on
        assert "must NOT contain names, rows" not in off
        assert on.startswith(off)


def test_a_drafted_recommendation_is_a_body_the_service_can_read():
    """Astra passed a SimpleNamespace here, which `dict(body)` cannot read, so
    every approved recommendation failed with 'That action failed.'"""
    from types import SimpleNamespace

    from app.ai.center_astra.tools.mutations import (
        DraftRecommendationArgs,
        recommendation_body,
    )

    args = DraftRecommendationArgs(body="Revise quadratics.", toCenter=True)
    body = recommendation_body(args)
    assert not isinstance(body, SimpleNamespace)
    data = dict(body)  # exactly what the service does with a non-model body
    assert data["body"] == "Revise quadratics."
    assert data["toCenter"] is True and data["center"] is True
    assert data["studentId"] is None and data["groupId"] is None
