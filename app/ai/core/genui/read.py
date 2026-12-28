"""Small readers for tool JSON, shared by the per-app card builders."""

from __future__ import annotations

import json
from typing import Any


def tool_data(output: Any) -> dict | None:
    """The tool's JSON object, or None for errors, truncation and non-objects."""
    if not isinstance(output, str):
        output = getattr(output, "content", output)
    try:
        data = json.loads(output) if isinstance(output, str) else output
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("error") or data.get("ok") is False:
        return None
    if data.get("truncated"):
        return None
    return data


def rows(data: dict, key: str) -> list[dict]:
    value = data.get(key)
    return (
        [row for row in value if isinstance(row, dict)]
        if isinstance(value, list)
        else []
    )


def sub(data: dict, key: str) -> dict:
    """The nested object under ``key``, or an empty one."""
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def day(value: Any) -> str:
    """The date part of an ISO timestamp."""
    return str(value)[:10] if value else "-"


def person(row: dict) -> str:
    name = " ".join(
        str(part) for part in (row.get("firstName"), row.get("lastName")) if part
    )
    return name or str(row.get("name") or row.get("email") or "-")


def naira(kobo: Any) -> str:
    if isinstance(kobo, bool) or not isinstance(kobo, int | float):
        return "-"
    return f"₦{kobo / 100:,.0f}"
