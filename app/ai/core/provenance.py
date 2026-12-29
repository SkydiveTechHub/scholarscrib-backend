"""Where an answer came from, in words the person can read.

Built from a finished lookup's own arguments and result: what was read, how it
was filtered, how many rows it had and when. Internal ids are left out, and so
are lookups that failed, because the answer does not come from them.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from app.ai.core.hitl import decode_proposal
from app.ai.core.results import SHOWING

_LABELS = {
    # admin
    "search_students": "Students",
    "get_student": "Student record",
    "get_student_topic_standings": "Topic standings",
    "get_student_deletion_impact": "What deleting a student removes",
    "list_questions": "Questions",
    "get_question": "Question",
    "question_form_options": "Question form options",
    "question_coverage": "Question coverage",
    "preview_question_export": "Question export preview",
    "lesson_tree": "Lesson tree",
    "browse_lessons": "Lessons",
    "get_topic_lesson": "Lesson",
    "list_material_subjects": "Library subjects",
    "list_materials": "Materials",
    "list_academic_terms": "Academic terms",
    "list_catalogue_subjects": "Subjects",
    "list_curriculums": "Curriculums",
    "list_topics": "Topics",
    "list_announcements": "Announcements",
    "preview_announcement_audience": "Announcement audience",
    "admin_stats": "Dashboard stats",
    "admin_overview": "Dashboard overview",
    "admin_analytics": "Analytics",
    "audit_log": "Audit log",
    "audit_actors": "People in the audit log",
    "list_rag_jobs": "Search index jobs",
    "list_admins": "Admin team",
    # center
    "list_assignments": "Assignments",
    "assignment_overview": "Assignment results",
    "assignment_student_rows": "Student results",
    "assignment_item_analysis": "Results by question",
    "student_scoped_detail": "Student's assigned work",
    "list_roster": "Student roster",
    "list_groups": "Groups",
    # student
    "get_study_plan": "Your study plan",
    "list_subjects": "Subjects",
    "get_dashboard_summary": "Your dashboard",
    "get_performance_summary": "Your performance",
    "get_topic_standings": "Your topic standings",
    "search_study_material": "Lessons, past questions and study materials",
    "list_memories": "What Astra remembers about you",
    "run_readonly_sql": "Curriculum catalogue",
}

_FILTERS = {
    "query": "Search",
    "search": "Search",
    "topic": "Topic",
    "classLevel": "Class",
    "classLevels": "Classes",
    "track": "Track",
    "tracks": "Tracks",
    "tier": "Tier",
    "tiers": "Tiers",
    "status": "Status",
    "state": "State",
    "examType": "Exam",
    "examTargets": "Exams",
    "examYear": "Year",
    "difficulty": "Difficulty",
    "term": "Term",
    "action": "Action",
    "sinceDays": "Days covered",
}
# The query here is SQL, not something to read.
_NO_FILTERS = frozenset({"run_readonly_sql"})
_ID = re.compile(r"\b(?:c[a-z0-9]{20,}|[0-9a-f]{8}-[0-9a-f-]{27})\b", re.IGNORECASE)
_SHOWING = re.compile(r"^(\d+) of (\d+)$")
_NAMED = ("student", "assignment", "topic", "lesson", "subject")
_MAX_VALUE = 80


def _value(raw: Any) -> str:
    """A filter value in words, or "" when it says nothing or is an id."""
    if raw is None or isinstance(raw, dict):
        return ""
    if isinstance(raw, bool):
        return "Yes" if raw else "No"
    if isinstance(raw, list):
        shown = [text for text in (_value(item) for item in raw[:5]) if text]
        more = len(raw) - 5
        return ", ".join(shown) + (f" and {more} more" if shown and more > 0 else "")
    text = " ".join(str(raw).split())
    if text.lower() == "all" or _ID.search(text):
        return ""
    return text if len(text) <= _MAX_VALUE else text[:_MAX_VALUE].rstrip() + "…"


def _name(row: Any) -> str:
    if not isinstance(row, dict):
        return ""
    full = " ".join(str(row.get(k) or "") for k in ("firstName", "lastName")).strip()
    return _value(full or row.get("name") or row.get("title"))


def _about(data: dict) -> str:
    """The record a single-record lookup opened, by name."""
    return _name(data) or next(
        (name for name in (_name(data.get(key)) for key in _NAMED) if name), ""
    )


def _rows(data: Any) -> tuple[int, int] | None:
    """Rows read and rows there are, when the result is one list."""
    if isinstance(data, list):
        return len(data), len(data)
    if not isinstance(data, dict):
        return None
    # A list inside one record (a student's exams) is a detail, not the rows read.
    if _name(data):
        return None
    lists = [key for key, value in data.items() if isinstance(value, list)]
    if len(lists) != 1:
        return None
    count = len(data[lists[0]])
    shown = data.get(SHOWING)
    found = (
        _SHOWING.match(str(shown.get(lists[0]))) if isinstance(shown, dict) else None
    )
    if found:
        return int(found[1]), int(found[2])
    page = data.get("pagination")
    total = page.get("total") if isinstance(page, dict) else None
    if isinstance(total, int) and not isinstance(total, bool) and total > count:
        return count, total
    return count, count


def describe(name: str, args: Any, output: Any) -> dict[str, Any] | None:
    """The source line for one finished lookup, or None when it is not one."""
    label = _LABELS.get(name)
    if label is None:
        return None
    if getattr(output, "status", None) == "error":
        return None
    content = getattr(output, "content", output)
    if not isinstance(content, str) or decode_proposal(content) is not None:
        return None
    try:
        data = json.loads(content)
    except ValueError:
        # Study material and the catalogue answer in text.
        data = None
    if isinstance(data, dict) and (data.get("ok") is False or data.get("error")):
        return None
    filters: list[dict[str, str]] = []
    given = args if isinstance(args, dict) and name not in _NO_FILTERS else {}
    for key, title in _FILTERS.items():
        value = _value(given.get(key))
        if value:
            filters.append({"label": title, "value": value})
    if isinstance(data, dict) and any(str(key).endswith("Id") for key in given):
        about = _about(data)
        if about:
            filters.insert(0, {"label": "For", "value": about})
    source: dict[str, Any] = {
        "label": label,
        "filters": filters,
        "readAt": datetime.now(UTC).isoformat(),
    }
    rows = _rows(data)
    if rows:
        source["rows"], source["total"] = rows
    return source
