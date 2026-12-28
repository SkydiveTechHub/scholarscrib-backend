"""Cards for the admin Astra, built from what its read tools returned.

Numbers come from the database, not the model. Anything an admin could read as
an answer key stays out (``list_questions`` rows are drawn without answers).
"""

from __future__ import annotations

from typing import Any

from app.ai.core.genui.build import build_surface
from app.ai.core.genui.components import (
    bar_chart,
    data_table,
    mastery_bars,
    stat_card,
)
from app.ai.core.genui.read import day, person, rows, sub, tool_data


def _label(key: str) -> str:
    return key.replace("_", " ").strip().capitalize()


def _students(d: dict) -> list[dict]:
    page = sub(d, "pagination")
    table = data_table(
        "students",
        ["Name", "Email", "Class", "Tier", "Status", "Last active"],
        [
            [
                person(r),
                r.get("email"),
                r.get("classLevel"),
                r.get("tier"),
                "Active" if r.get("isActive") else "Suspended",
                day(r.get("lastActiveAt")),
            ]
            for r in rows(d, "students")
        ],
        title="Students",
        total=page.get("total"),
    )
    return build_surface("data_students", [table] if table else [])


def _student(d: dict) -> list[dict]:
    if not d.get("id"):
        return []
    cards = [
        stat_card("attempts", "Attempts", d.get("attemptCount", 0)),
        stat_card("mastered", "Mastered topics", d.get("masteredTopicCount", 0)),
        stat_card("reviews", "Flashcard reviews", d.get("flashcardReviewCount", 0)),
    ]
    return build_surface("data_student", cards)


def _standings(d: dict) -> list[dict]:
    items = [
        (
            f"{r.get('title')} ({r.get('subjectName')})"
            if r.get("subjectName")
            else str(r.get("title") or ""),
            r.get("mastery"),
        )
        for r in rows(d, "topics")
    ]
    chart = mastery_bars("topics", items, title="Topic mastery")
    return build_surface("data_standings", [chart] if chart else [])


def _deletion_impact(d: dict) -> list[dict]:
    impact = sub(d, "impact")
    chart = bar_chart(
        "impact",
        [(_label(k), v, None) for k, v in impact.items()],
        title="What deleting this student removes",
    )
    return build_surface("data_impact", [chart] if chart else [])


def _questions(d: dict) -> list[dict]:
    page = sub(d, "pagination")
    table = data_table(
        "questions",
        ["Exam", "Year", "No.", "Type", "Difficulty", "Marks", "Question"],
        [
            [
                r.get("examType"),
                r.get("examYear"),
                r.get("questionNumber"),
                r.get("questionType"),
                r.get("difficulty"),
                r.get("marks"),
                r.get("questionText"),
            ]
            for r in rows(d, "questions")
        ],
        title="Questions",
        total=page.get("total"),
    )
    return build_surface("data_questions", [table] if table else [])


def _coverage(d: dict) -> list[dict]:
    chart = bar_chart(
        "coverage",
        [
            (f"{r.get('name')} ({r.get('code')})", r.get("total", 0), None)
            for r in rows(d, "subjects")
        ],
        title="Questions per subject",
    )
    return build_surface("data_coverage", [chart] if chart else [])


def _stats(d: dict) -> list[dict]:
    cards = [
        stat_card(key, label, d[key])
        for key, label in (
            ("students", "Students"),
            ("questions", "Questions"),
            ("attempts", "Attempts"),
        )
        if key in d
    ]
    return build_surface("data_stats", cards)


def _overview(d: dict) -> list[dict]:
    children: list[dict[str, Any] | None] = [
        bar_chart(
            "subjects",
            [
                (r.get("name"), r.get("questionCount", 0), None)
                for r in rows(d, "subjects")
            ],
            title="Questions per subject",
        ),
        bar_chart(
            "exams",
            [(r.get("label"), r.get("count", 0), None) for r in rows(d, "byExam")],
            title="By exam",
        ),
        bar_chart(
            "difficulty",
            [
                (r.get("label"), r.get("count", 0), None)
                for r in rows(d, "byDifficulty")
            ],
            title="By difficulty",
        ),
    ]
    return build_surface("data_overview", [c for c in children if c])


def _analytics(d: dict) -> list[dict]:
    funnel = sub(d, "funnel")
    children: list[dict[str, Any] | None] = [
        bar_chart(
            "signups",
            [(r.get("month"), r.get("n", 0), None) for r in rows(d, "signupsByMonth")],
            title="Sign-ups by month",
        ),
        bar_chart(
            "funnel",
            [
                ("Signed up", funnel.get("signedUp"), None),
                ("Practised", funnel.get("practised"), None),
                ("Assessed", funnel.get("assessed"), None),
                ("Paid", funnel.get("paid"), None),
            ],
            title="Student funnel",
        ),
    ]
    return build_surface("data_analytics", [c for c in children if c])


def _audit(d: dict) -> list[dict]:
    page = sub(d, "pagination")
    table = data_table(
        "audit",
        ["When", "Action", "Entity", "Summary"],
        [
            [
                day(r.get("createdAt")),
                r.get("action"),
                r.get("entity"),
                r.get("summary"),
            ]
            for r in rows(d, "entries")
        ],
        title="Audit log",
        total=page.get("total"),
    )
    return build_surface("data_audit", [table] if table else [])


def _rag_jobs(d: dict) -> list[dict]:
    table = data_table(
        "jobs",
        ["Source", "Status", "Chunks", "Created", "Error"],
        [
            [
                r.get("source"),
                r.get("status"),
                r.get("chunks"),
                day(r.get("createdAt")),
                r.get("error"),
            ]
            for r in rows(d, "jobs")
        ],
        title="Indexing jobs",
    )
    return build_surface("data_jobs", [table] if table else [])


_BUILDERS = {
    "search_students": _students,
    "get_student": _student,
    "get_student_topic_standings": _standings,
    "get_student_deletion_impact": _deletion_impact,
    "list_questions": _questions,
    "question_coverage": _coverage,
    "admin_stats": _stats,
    "admin_overview": _overview,
    "admin_analytics": _analytics,
    "audit_log": _audit,
    "list_rag_jobs": _rag_jobs,
}


def admin_surface_for_tool(name: str, output: Any) -> list[dict]:
    builder = _BUILDERS.get(name)
    data = tool_data(output) if builder else None
    return builder(data) if builder and data is not None else []
