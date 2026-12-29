"""Reusable server-built components, shared by every Astra (student, admin, center).

Each helper returns a component dict for ``build_surface``. Text is trimmed to
the catalog's limits here so a long cell shortens instead of dropping the card.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.ai.core.genui.build import build_surface, update_surface

MAX_ROWS = 50
MAX_COLUMNS = 8
MAX_BARS = 24


def _cell(value: Any, limit: int = 200) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value).strip()[:limit] or "-"


def data_table(
    component_id: str,
    columns: list[str],
    rows: list[list[Any]],
    *,
    title: str | None = None,
    total: int | None = None,
) -> dict[str, Any] | None:
    """A read-only table. ``total`` is the full count when ``rows`` is a page."""
    columns = [_cell(c, 40) for c in columns][:MAX_COLUMNS]
    if not columns or not rows:
        return None
    shown = [
        [_cell(value) for value in row[: len(columns)]]
        + ["-"] * (len(columns) - len(row))
        for row in rows[:MAX_ROWS]
    ]
    component: dict[str, Any] = {
        "id": component_id,
        "component": "DataTable",
        "columns": columns,
        "rows": shown,
    }
    if title:
        component["title"] = title[:120]
    if total is not None and total >= len(shown):
        component["total"] = int(total)
    return component


def bar_chart(
    component_id: str,
    items: Sequence[tuple[Any, Any, str | None]],
    *,
    title: str | None = None,
) -> dict[str, Any] | None:
    """Bars for ``(label, value, display)``. Negative or non-numeric values drop."""
    bars = []
    for label, value, display in items:
        if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
            continue
        bar: dict[str, Any] = {"label": _cell(label, 80), "value": float(value)}
        if display:
            bar["display"] = str(display)[:40]
        bars.append(bar)
    if not bars:
        return None
    component: dict[str, Any] = {
        "id": component_id,
        "component": "BarChart",
        "items": bars[:MAX_BARS],
    }
    if title:
        component["title"] = title[:120]
    return component


def _short(value: Any, limit: int) -> str:
    return str(value).strip()[:limit] if value not in (None, "") else ""


def proposal_surface(proposal: dict) -> list[dict]:
    """The approval card for a pending change. State lives in the chat, not here."""
    action_id = _short(proposal.get("actionId"), 64)
    summary = _short(proposal.get("summary"), 3000)
    if not action_id or not summary:
        return []
    card: dict[str, Any] = {
        "id": "proposal",
        "component": "ActionProposal",
        "actionId": action_id,
        "summary": summary,
        "destructive": bool(proposal.get("destructive")),
    }
    steps = proposal.get("steps")
    if isinstance(steps, list) and steps:
        card["steps"] = [
            {
                "summary": _short(step.get("summary"), 2000),
                "destructive": bool(step.get("destructive")),
                **({"details": step["details"]} if step.get("details") else {}),
            }
            for step in steps
        ]
        note = _short(proposal.get("note"), 400)
        if note:
            card["note"] = note
    return build_surface("proposal", [card])


def _settled_steps(card: dict, approved: bool, result: dict | None) -> list[dict]:
    """The card's steps with how each one ended."""
    steps = [step for step in card.get("steps") or [] if isinstance(step, dict)]
    ended = (result or {}).get("steps")
    if not approved or not isinstance(ended, list) or len(ended) != len(steps):
        return steps
    return [
        {
            **step,
            "status": outcome.get("status"),
            "outcome": _short(outcome.get("message"), 400),
        }
        for step, outcome in zip(steps, ended, strict=True)
    ]


def stat_card(
    component_id: str, label: str, value: Any, hint: str | None = None
) -> dict[str, Any]:
    card: dict[str, Any] = {
        "id": component_id,
        "component": "StatCard",
        "label": _short(label, 80),
        "value": _short(value, 80) or "-",
    }
    if hint:
        card["hint"] = _short(hint, 120)
    return card


def mastery_bars(
    component_id: str, items: list[tuple[str, Any]], *, title: str | None = None
) -> dict[str, Any] | None:
    """0-100 percent bars. Values are clamped; non-numbers are dropped."""
    bars = []
    for label, value in items:
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        name = _short(label, 80)
        if name:
            bars.append({"label": name, "percent": max(0.0, min(100.0, float(value)))})
    if not bars:
        return None
    component: dict[str, Any] = {
        "id": component_id,
        "component": "MasteryBars",
        "items": bars[:12],
    }
    if title:
        component["title"] = title[:120]
    return component


def _proposal_card(surface: list[dict]) -> dict | None:
    for message in surface:
        create = message.get("createSurface")
        if isinstance(create, dict) and create.get("surfaceId") == "proposal":
            for component in create.get("components") or []:
                if component.get("component") == "ActionProposal":
                    return component
    return None


def proposal_outcome(
    surface: list[dict],
    *,
    approved: bool,
    result: dict | None,
    tool: str | None,
    defaults: dict[str, str] | None = None,
    links: dict[str, tuple[str, str]] | None = None,
) -> list[dict]:
    """The message that turns an approval card into its done, dismissed or failed
    state, in place. ``[]`` when the message has no approval card.

    ``defaults`` gives friendly outcome text per tool for when the result carries
    none; ``links`` maps a tool to ``(label, path)`` shown after a success. Only
    that friendly text and the link go out: raw results and ids stay on the server.
    """
    card = _proposal_card(surface)
    if card is None:
        return []
    ok = isinstance(result, dict) and bool(result.get("ok"))
    if not approved:
        status, outcome = "dismissed", "No changes were made."
    elif ok:
        status = "applied"
        outcome = _short((result or {}).get("message"), 200) or (defaults or {}).get(
            str(tool), "Done."
        )
    else:
        status = "failed"
        outcome = (
            _short((result or {}).get("error"), 200) or "That change could not be made."
        )
    updated: dict[str, Any] = {
        "id": card["id"],
        "component": "ActionProposal",
        "actionId": card["actionId"],
        "summary": card["summary"],
        "destructive": bool(card.get("destructive")),
        "status": status,
        "outcome": outcome,
    }
    steps = _settled_steps(card, approved, result)
    done = [str(tool)] if status == "applied" else []
    if steps:
        updated["steps"] = steps
        if card.get("note"):
            updated["note"] = card["note"]
        ended = (result or {}).get("steps") if approved else None
        if isinstance(ended, list):
            updated["outcome"] = _short((result or {}).get("headline"), 200) or outcome
            done = [str(s.get("tool")) for s in ended if s.get("status") == "done"]
    link = (
        next((links[name] for name in done if name in links), None) if links else None
    )
    if link:
        updated["linkLabel"], updated["linkPath"] = link
    return update_surface("proposal", [updated])
