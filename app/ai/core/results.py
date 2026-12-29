"""What a lookup tells the model: small, honest about what was left out, and
free of secrets and internal error text."""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from app.core.errors import ApiError
from app.core.logger import logger

RESULT_LIMIT = 8000
LOOKUP_FAILED = "The lookup failed. Say so; don't guess."

# Beside a list that is not complete: {"showing": {"students": "30 of 214"}}.
SHOWING = "showing"

_SECRET_KEYS = frozenset(
    {
        "password",
        "passwordHash",
        "password_hash",
        "accessToken",
        "token",
        "signature",
        "apiKey",
        "api_key",
    }
)


def showing(shown: int, total: int) -> str:
    return f"{shown} of {total}"


def _page_total(value: dict) -> int | None:
    page = value.get("pagination")
    total = page.get("total") if isinstance(page, dict) else None
    return total if isinstance(total, int) and not isinstance(total, bool) else None


def _scrub_dict(value: dict, list_limit: int, string_limit: int) -> dict:
    out: dict[Any, Any] = {}
    counts: dict[str, str] = {}
    lists = [k for k, v in value.items() if isinstance(v, list)]
    # A page's total describes its rows, so only when there is one list.
    page_total = _page_total(value) if len(lists) == 1 else None
    for key, item in value.items():
        if key in _SECRET_KEYS:
            continue
        out[key] = scrub(item, list_limit=list_limit, string_limit=string_limit)
        if isinstance(item, list):
            shown = min(len(item), list_limit)
            total = max(len(item), page_total or 0)
            if shown < total:
                counts[str(key)] = showing(shown, total)
    if counts:
        known = out.get(SHOWING)
        out[SHOWING] = {**(known if isinstance(known, dict) else {}), **counts}
    return out


def scrub(value: Any, *, list_limit: int = 30, string_limit: int = 500) -> Any:
    """``value`` without secrets, with long lists and strings cut."""
    if isinstance(value, dict):
        return _scrub_dict(value, list_limit, string_limit)
    if isinstance(value, list):
        return [
            scrub(item, list_limit=list_limit, string_limit=string_limit)
            for item in value[:list_limit]
        ]
    if isinstance(value, str) and len(value) > string_limit:
        return value[:string_limit] + "…"
    return value


def dumps(data: Any, *, limit: int = RESULT_LIMIT) -> str:
    """``data`` as JSON within ``limit`` characters. Always valid JSON: when it is
    too long, lists get shorter and say how many rows they had."""
    if isinstance(data, list) and len(data) > 30:
        # A bare list has nowhere to say it was cut.
        data = {"items": data}
    text = ""
    for list_limit, string_limit in ((30, 500), (15, 240), (8, 160), (4, 120), (2, 80)):
        shaped = data
        if isinstance(data, list) and len(data) > list_limit:
            shaped = {"items": data}
        text = json.dumps(
            scrub(shaped, list_limit=list_limit, string_limit=string_limit),
            default=str,
        )
        if len(text) <= limit:
            return text
    return json.dumps(
        {"truncated": True, "note": "Too much to show. Ask for something narrower."}
    )


def _invalid(error: ValidationError) -> str:
    problems = []
    for item in error.errors()[:5]:
        where = ".".join(str(part) for part in item.get("loc") or ())
        message = str(item.get("msg") or "not valid")
        problems.append(f"{where}: {message}" if where else message)
    return "Invalid arguments. " + "; ".join(problems)


def error_text(error: BaseException) -> str:
    """What the model is told when a tool fails, in words it can pass on."""
    # ToolNode wraps bad arguments and keeps the original as ``source``.
    error = getattr(error, "source", None) or error
    if isinstance(error, ApiError):
        return str(error)
    if isinstance(error, ValidationError):
        return _invalid(error)
    if isinstance(error, TimeoutError):
        return "The lookup took too long. Say so; don't guess."
    logger.error("astra tool failed", exc_info=error)
    return LOOKUP_FAILED


def error_payload(error: BaseException) -> str:
    return json.dumps({"ok": False, "error": error_text(error)})
