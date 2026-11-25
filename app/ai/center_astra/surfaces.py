"""Cards for the center (tutor-owner) Astra, built from its read tools.

Every figure is already scoped to what this tutor may see; nothing here widens
it. ``get_student_mastery`` fails closed by design and has no card.
"""

from __future__ import annotations

from typing import Any

from app.ai.core.genui.build import build_surface
from app.ai.core.genui.components import bar_chart, data_table, stat_card
from app.ai.core.genui.read import day, person, rows, sub, tool_data


def _pct(value: Any) -> str:
    return (
        f"{value:g}%"
        if isinstance(value, int | float) and not isinstance(value, bool)
        else "-"
    )


def _minutes(seconds: Any) -> str:
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, int | float)
        or seconds <= 0
    ):
        return "-"
    return f"{round(seconds / 60)} min"


def _assignments(d: dict) -> list[dict]:
    table = data_table(
        "assignments",
        ["Title", "Type", "Status", "Due", "Targets"],
        [
            [
                r.get("title"),
                r.get("taskType"),
                r.get("status"),
                day(r.get("dueAt")),
                len(r.get("targets") or []),
            ]
            for r in rows(d, "assignments")
        ],
        title="Assignments",
    )
    return build_surface("data_assignments", [table] if table else [])


def _overview(d: dict) -> list[dict]:
    scores = sub(d, "scores")
    counts = sub(d, "counts")
    children: list[dict[str, Any] | None] = []
    if scores.get("average") is not None:
        children.append(stat_card("average", "Average score", _pct(scores["average"])))
    if scores.get("median") is not None:
        children.append(stat_card("median", "Median score", _pct(scores["median"])))
    children.append(
        bar_chart(
            "status",
            [
                ("Not started", counts.get("notStarted"), None),
                ("In progress", counts.get("inProgress"), None),
                ("Submitted", counts.get("submitted"), None),
                ("Late", counts.get("late"), None),
                ("Overdue", counts.get("overdue"), None),
            ],
            title="Where students are",
        )
    )
    children.append(
        bar_chart(
            "scores",
            [
                (r.get("band"), r.get("count", 0), None)
                for r in rows(scores, "distribution")
            ],
            title="Score distribution",
        )
    )
    return build_surface("data_overview", [c for c in children if c])


def _student_rows(d: dict) -> list[dict]:
    table = data_table(
        "students",
        ["Student", "Class", "Status", "Score", "Grade", "Time"],
        [
            [
                person(r),
                r.get("classLevel"),
                str(r.get("status") or "").replace("_", " "),
                _pct(r.get("score")),
                r.get("grade"),
                _minutes(r.get("timeSpentSeconds")),
            ]
            for r in rows(d, "students")
        ],
        title="Student results",
    )
    return build_surface("data_results", [table] if table else [])


def _item_analysis(d: dict) -> list[dict]:
    items = []
    for r in rows(d, "items"):
        percent = r.get("percentCorrect")
        if isinstance(percent, int | float) and not isinstance(percent, bool):
            items.append(
                (str(r.get("questionText") or "Question")[:60], percent, _pct(percent))
            )
    chart = bar_chart("items", items, title="Percent correct, hardest first")
    return build_surface("data_items", [chart] if chart else [])


def _roster(d: dict) -> list[dict]:
    children: list[dict[str, Any] | None] = []
    count, limit = d.get("activeCount"), d.get("activeLimit")
    if isinstance(count, int) and not isinstance(count, bool):
        # Paid plans have no cap, and the tool reports that as a null limit.
        capped = isinstance(limit, int) and not isinstance(limit, bool)
        children.append(
            stat_card(
                "active",
                "Active members",
                f"{count} of {limit}" if capped else str(count),
                None if capped else "No limit on your plan",
            )
        )
    children.append(
        data_table(
            "roster",
            ["Name", "Kind", "Class", "Track", "Status", "Joined"],
            [
                [
                    person(r),
                    r.get("kind"),
                    r.get("classLevel"),
                    r.get("track"),
                    r.get("status"),
                    day(r.get("joinedAt")),
                ]
                for r in rows(d, "members")
            ],
            title="Roster",
        )
    )
    return build_surface("data_roster", [c for c in children if c])


def _student_detail(d: dict) -> list[dict]:
    topics = [
        (str(r.get("topicTitle") or "Topic"), r["accuracy"], _pct(r["accuracy"]))
        for r in rows(d, "topicBreakdown")
        if isinstance(r.get("accuracy"), int | float)
        and not isinstance(r["accuracy"], bool)
    ]
    children = [
        data_table(
            "history",
            ["Assignment", "Type", "Score", "Grade", "Submitted"],
            [
                [
                    r.get("title"),
                    r.get("taskType"),
                    _pct(r.get("score")),
                    r.get("grade"),
                    day(r.get("submittedAt")),
                ]
                for r in rows(d, "history")
            ],
            title="History",
        ),
        bar_chart("topics", topics, title="Accuracy by topic"),
    ]
    return build_surface("data_student", [c for c in children if c])


_BUILDERS = {
    "list_assignments": _assignments,
    "assignment_overview": _overview,
    "assignment_student_rows": _student_rows,
    "assignment_item_analysis": _item_analysis,
    "list_roster": _roster,
    "student_scoped_detail": _student_detail,
}


def center_surface_for_tool(name: str, output: Any) -> list[dict]:
    builder = _BUILDERS.get(name)
    data = tool_data(output) if builder else None
    return builder(data) if builder and data is not None else []
