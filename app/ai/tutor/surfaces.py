"""Cards Astra shows beside its text, built from tool results and proposals.

The numbers come from the database through the read tools, never from the
model, so a progress chart cannot be made up. Each builder returns A2UI
messages, or ``[]`` when there is nothing worth drawing.
"""

from __future__ import annotations

import json
from typing import Any

from app.ai.core.genui.build import build_surface
from app.ai.core.genui.components import proposal_outcome as _outcome
from app.ai.core.genui.components import proposal_surface  # noqa: F401 (re-export)

_MAX_BARS = 12
_MAX_SESSIONS = 12


def _percent(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return max(0.0, min(100.0, float(value)))


def _text(value: Any, limit: int = 80) -> str:
    return str(value).strip()[:limit] if value not in (None, "") else ""


def _performance(data: dict) -> list[dict]:
    items = []
    for row in data.get("subjects") or []:
        percent = _percent(row.get("mastery")) if isinstance(row, dict) else None
        name = _text(row.get("name")) if isinstance(row, dict) else ""
        if percent is not None and name:
            items.append({"label": name, "percent": percent})
    children: list[dict] = []
    attempts = data.get("attemptTotal")
    if isinstance(attempts, int) and not isinstance(attempts, bool):
        children.append(
            {
                "id": "attempts",
                "component": "StatCard",
                "label": "Questions answered",
                "value": str(attempts),
            }
        )
    if items:
        children.append(
            {
                "id": "mastery",
                "component": "MasteryBars",
                "title": "Mastery by subject",
                "items": items[:_MAX_BARS],
            }
        )
    return build_surface("data_performance", children)


def _dashboard(data: dict) -> list[dict]:
    children: list[dict] = []
    accuracy = _percent(data.get("accuracy"))
    if accuracy is not None:
        children.append(
            {
                "id": "accuracy",
                "component": "StatCard",
                "label": "Accuracy",
                "value": f"{round(accuracy)}%",
            }
        )
    streak = data.get("streak")
    if isinstance(streak, int) and not isinstance(streak, bool):
        children.append(
            {
                "id": "streak",
                "component": "StatCard",
                "label": "Study streak",
                "value": f"{streak} day{'' if streak == 1 else 's'}",
            }
        )
    today = _sessions(data.get("todayItems"), "Today")
    if today:
        children.append(today)
    return build_surface("data_dashboard", children)


def _sessions(raw: Any, title: str) -> dict | None:
    rows = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("topicTitle") or item.get("title"), 120)
        if not name:
            continue
        minutes = item.get("durationMinutes")
        detail = _text(item.get("activityType"), 60)
        if isinstance(minutes, int) and not isinstance(minutes, bool):
            detail = f"{detail} · {minutes} min" if detail else f"{minutes} min"
        rows.append(
            {
                "date": _text(item.get("date"), 40),
                "title": name,
                "detail": detail,
                "status": _text(item.get("status"), 24),
            }
        )
    if not rows:
        return None
    return {
        "id": "sessions",
        "component": "SessionList",
        "title": title,
        "items": rows[:_MAX_SESSIONS],
    }


def _study_plan(data: dict) -> list[dict]:
    plan = data.get("plan")
    if not isinstance(plan, dict):
        return []
    sessions = _sessions(plan.get("upcomingItems"), "Upcoming sessions")
    return build_surface("data_plan", [sessions] if sessions else [])


def _standings(data: dict) -> list[dict]:
    items = []
    for row in data.get("topics") or []:
        if not isinstance(row, dict):
            continue
        percent = _percent(row.get("mastery"))
        title = _text(row.get("title"))
        subject = _text(row.get("subjectName"), 30)
        if percent is None or not title:
            continue
        label = f"{title} ({subject})" if subject else title
        items.append({"label": label[:80], "percent": percent})
    if not items:
        return []
    return build_surface(
        "data_standings",
        [
            {
                "id": "topics",
                "component": "MasteryBars",
                "title": "Topic mastery",
                "items": items[:_MAX_BARS],
            }
        ],
    )


def _quiz(data: dict) -> list[dict]:
    quiz_id = _text(data.get("quizId"), 64)
    questions = []
    for item in data.get("questions") or []:
        if not isinstance(item, dict):
            continue
        prompt = _text(item.get("prompt"), 1000)
        choices = [_text(c, 300) for c in item.get("choices") or []]
        if prompt and 2 <= len(choices) <= 4 and all(choices):
            questions.append({"prompt": prompt, "choices": choices})
    if not quiz_id or not questions:
        return []
    return build_surface(
        f"quiz_{quiz_id}",
        [
            {
                "id": "quiz",
                "component": "Quiz",
                "quizId": quiz_id,
                "title": _text(data.get("title"), 120),
                "questions": questions[:5],
            }
        ],
    )


_BUILDERS = {
    "create_quiz": _quiz,
    "get_performance_summary": _performance,
    "get_dashboard_summary": _dashboard,
    "get_study_plan": _study_plan,
    "get_topic_standings": _standings,
}


def surface_for_tool(name: str, output: Any) -> list[dict]:
    """A2UI messages for one finished read tool, or ``[]``."""
    builder = _BUILDERS.get(name)
    if builder is None:
        return []
    if not isinstance(output, str):
        output = getattr(output, "content", output)
    try:
        data = json.loads(output) if isinstance(output, str) else output
    except ValueError:
        return []
    if not isinstance(data, dict) or data.get("error"):
        return []
    return builder(data)


# --- the decision: update the approval card in place -----------------------

_PLAN_LINK = ("View study plan", "/study-plan")
_LINKED_TOOLS = frozenset(
    {
        "create_study_plan",
        "update_study_plan",
        "set_study_plan_positions",
        "set_study_plan_item_status",
    }
)
_DEFAULT_OUTCOME = {
    "create_study_plan": "Your study plan is ready.",
    "update_study_plan": "Your study plan was updated.",
    "delete_study_plan": "Your study plan was archived.",
    "set_study_plan_positions": "Your class position was updated.",
    "set_study_plan_item_status": "Session updated.",
    "remember": "Saved to what Astra remembers.",
}


def proposal_outcome(
    surface: list[dict],
    *,
    approved: bool,
    result: dict | None,
    tool: str | None,
) -> list[dict]:
    """Wording and a link to what changed, on top of the shared builder."""
    return _outcome(
        surface,
        approved=approved,
        result=result,
        tool=tool,
        defaults=_DEFAULT_OUTCOME,
        links={
            **dict.fromkeys(_LINKED_TOOLS, _PLAN_LINK),
            "remember": ("See what Astra remembers", "/settings?tab=study"),
        },
    )
