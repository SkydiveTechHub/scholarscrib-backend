"""Shared action-proposal payload and resume helpers.

Product modules supply editable-field maps and args validators; this module
owns the public SSE shape and merge/validate of client edits.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from app.ai.core.action.steps import steps_of
from app.core.errors import ApiError

# key, label, type, required, max_length
EditableField = tuple[str, str, str, bool, int | None]
EditableMap = dict[str, tuple[EditableField, ...]]


def fields_from_map(
    editable: EditableMap,
    tool: str,
    args: dict,
    *,
    skip: bool = False,
) -> list[dict] | None:
    """Build approval-card field descriptors from an editable map."""
    if skip or not isinstance(args, dict):
        return None
    spec = editable.get(tool)
    if not spec:
        return None
    fields: list[dict] = []
    for key, label, kind, required, max_length in spec:
        if key not in args:
            continue
        field: dict[str, Any] = {
            "key": key,
            "label": label,
            "type": kind,
            "required": required,
        }
        if max_length is not None:
            field["maxLength"] = max_length
        fields.append(field)
    return fields or None


def _plain_args(args: dict) -> list[tuple[str, Any]]:
    """Arguments under readable names. An id means nothing to a reader: the
    summary names the record, and a list of ids becomes how many there are."""
    named: list[tuple[str, Any]] = []
    for key, value in args.items():
        words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(key)).lower().split()
        if words[-1:] == ["id"]:
            continue
        if words[-1:] == ["ids"]:
            if isinstance(value, list) and value:
                kind = " ".join(words[:-1]) or "record"
                named.append((f"Number of {kind}s", len(value)))
            continue
        named.append((" ".join(words).capitalize(), value))
    return named


def step_details(
    args: dict, fields: list[dict] | None, *, show_args: bool
) -> list[dict[str, str]]:
    """What one of several changes will write, since its card has no inputs.

    The same as a card for that change alone would show: its fields, or for the
    consoles every argument but raw ids when it has none.
    """
    if fields:
        named = [(str(f["label"]), args.get(f["key"])) for f in fields]
    elif show_args:
        named = _plain_args(args)
    else:
        return []
    details: list[dict[str, str]] = []
    for label, value in named:
        if value is None or value == "" or value == []:
            continue
        if isinstance(value, bool):
            text = "Yes" if value else "No"
        elif isinstance(value, str):
            text = value
        else:
            text = json.dumps(value, ensure_ascii=False, default=str)
        details.append({"label": label, "value": text})
    return details


def public_proposal(
    pending: dict[str, Any],
    checkpoint_id: str | None,
    *,
    fields_for: Callable[[str, dict], list[dict] | None] | None = None,
    show_args: bool = False,
) -> dict:
    """SSE / API shape for an approval card. ``status`` starts as pending."""
    raw_args = pending.get("args")
    args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
    tool = str(pending.get("tool") or "")
    fields = pending.get("fields")
    if not isinstance(fields, list):
        fields = fields_for(tool, args) if fields_for else None
    payload: dict[str, Any] = {
        "actionId": pending.get("actionId"),
        "checkpointId": checkpoint_id,
        "tool": pending.get("tool"),
        "args": args,
        "summary": pending.get("summary") or "Please confirm this change.",
        "destructive": bool(pending.get("destructive")),
        "kind": "actionProposal",
        "status": "pending",
    }
    if fields:
        payload["fields"] = fields
    steps = steps_of(pending)
    if steps:
        payload["steps"] = [_public_step(step, fields_for, show_args) for step in steps]
        if pending.get("note"):
            payload["note"] = pending["note"]
    return payload


def _public_step(
    step: dict[str, Any],
    fields_for: Callable[[str, dict], list[dict] | None] | None,
    show_args: bool,
) -> dict[str, Any]:
    raw = step.get("args")
    args: dict[str, Any] = raw if isinstance(raw, dict) else {}
    fields = step.get("fields")
    if not isinstance(fields, list):
        fields = fields_for(str(step.get("tool") or ""), args) if fields_for else None
    details = step_details(args, fields, show_args=show_args)
    return {
        "tool": step.get("tool"),
        "summary": step.get("summary") or "Please confirm this change.",
        "destructive": bool(step.get("destructive")),
        **({"details": details} if details else {}),
    }


def check_field(field: dict, value: Any) -> None:
    kind = field.get("type")
    if kind == "string":
        if not isinstance(value, str):
            raise ApiError(400, "Invalid action payload")
        max_length = field.get("maxLength")
        if isinstance(max_length, int) and len(value) > max_length:
            raise ApiError(400, "Invalid action payload")
        if field.get("required") and not value.strip():
            raise ApiError(400, "Invalid action payload")
        return
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ApiError(400, "Invalid action payload")
        return
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ApiError(400, "Invalid action payload")
        return
    raise ApiError(400, "Invalid action payload")


def merge_resume_args(
    pending: dict[str, Any],
    args: dict | None,
    *,
    fields_for: Callable[[str, dict], list[dict] | None],
) -> dict[str, Any]:
    """Merge client edits onto stored args; identity keys stay frozen."""
    raw_stored = pending.get("args")
    stored: dict[str, Any] = raw_stored if isinstance(raw_stored, dict) else {}
    if args is None:
        return dict(stored)
    if not isinstance(args, dict):
        raise ApiError(400, "Invalid action payload")
    if set(args) - set(stored):
        raise ApiError(400, "Invalid action payload")
    fields = pending.get("fields")
    if not isinstance(fields, list):
        fields = fields_for(str(pending.get("tool") or ""), stored) or []
    editable: dict[str, dict] = {}
    for field in fields:
        if isinstance(field, dict) and isinstance(field.get("key"), str):
            editable[field["key"]] = field
    merged = dict(stored)
    for key, value in args.items():
        field = editable.get(key)
        if field is None:
            if value != stored.get(key):
                raise ApiError(400, "Invalid action payload")
            continue
        check_field(field, value)
        merged[key] = value
    for field in editable.values():
        if field.get("required") and merged.get(field["key"]) in (None, ""):
            raise ApiError(400, "Invalid action payload")
    return merged


def resume_command(
    pending: dict[str, Any],
    approved: bool,
    args: dict | None,
    *,
    resolve_args: Callable[[dict[str, Any], dict | None], dict],
    require_args_on_approve: bool = False,
) -> dict:
    """Command passed to the interrupted graph. Rejection drops ``args``."""
    if not approved:
        return {"approved": False}
    steps = steps_of(pending)
    if steps:
        # The steps are approved as they are shown.
        if args:
            raise ApiError(400, "Invalid action payload")
        if not require_args_on_approve:
            return {"approved": True}
        return {
            "approved": True,
            "steps": [resolve_args(step, None) for step in steps],
        }
    if args is None and not require_args_on_approve:
        return {"approved": True}
    return {"approved": True, "args": resolve_args(pending, args)}
