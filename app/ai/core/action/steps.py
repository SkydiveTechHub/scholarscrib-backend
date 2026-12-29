"""Several changes on one approval card.

One change keeps the payload it always had. When Astra proposes more in the same
turn, the payload gets ``steps`` and the person decides on all of them together.
Approved steps run in order and stop at the first that fails: what was done
before it stays, and what comes after it is not run.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)

from app.ai.core.hitl import decode_proposal
from app.core.errors import ApiError
from app.core.ids import cuid
from app.core.logger import logger

MAX_STEPS = 10
# The payload's ``tool`` when it holds several changes.
SEVERAL = "several_changes"

DONE, FAILED, NOT_RUN = "done", "failed", "not_run"

RunOne = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def steps_of(payload: Any) -> list[dict[str, Any]]:
    """The steps of a card with several changes, or [] for a single change."""
    steps = payload.get("steps") if isinstance(payload, dict) else None
    if not isinstance(steps, list):
        return []
    return [step for step in steps if isinstance(step, dict)]


def _text(message: ToolMessage) -> str:
    content = message.content
    return content if isinstance(content, str) else str(content)


def _failed(message: ToolMessage) -> bool:
    if message.status == "error":
        return True
    try:
        data = json.loads(_text(message))
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("ok") is False


def _left_out(failed: int, over: int) -> str:
    """What the card must admit is not on it."""
    parts = []
    if failed:
        what = "One more change" if failed == 1 else f"{failed} more changes"
        parts.append(
            f"{what} could not be prepared and "
            f"{'is' if failed == 1 else 'are'} not included, so ask for "
            f"{'it' if failed == 1 else 'them'} again after this."
        )
    if over:
        parts.append(
            f"Only {MAX_STEPS} changes fit on one card. {over} more "
            f"{'is' if over == 1 else 'are'} not included, so ask for "
            f"{'it' if over == 1 else 'them'} after this."
        )
    return " ".join(parts)


def _rounds(messages: Sequence[BaseMessage]) -> list[list[ToolMessage]]:
    """Tool results since the latest question, by round, oldest first."""
    rounds: list[list[ToolMessage]] = [[]]
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, ToolMessage):
            rounds[-1].append(message)
        elif isinstance(message, AIMessage) and rounds[-1]:
            rounds.append([])
    return [found[::-1] for found in reversed(rounds) if found]


def proposals_since_question(
    messages: Sequence[BaseMessage],
) -> list[list[dict[str, Any]]]:
    """What each round of tools since the latest question proposed."""
    return [
        [p for m in found if (p := decode_proposal(_text(m))) is not None]
        for found in _rounds(messages)
    ]


def _target(proposal: dict[str, Any]) -> tuple[Any, dict[str, Any]] | None:
    """The change and the records it is for, or None when it names no record."""
    args = proposal.get("args")
    ids = {
        key: value
        for key, value in (args if isinstance(args, dict) else {}).items()
        if value and (key == "ids" or key.endswith(("Id", "Ids")))
    }
    return (proposal.get("tool"), ids) if ids else None


def with_card_note(payload: dict[str, Any], note: str) -> dict[str, Any]:
    """The card with one more thing it must admit."""
    summary = f"{payload.get('summary') or ''}\n\n{note}".strip()
    if not steps_of(payload):
        return {**payload, "summary": summary}
    noted = " ".join(filter(None, (payload.get("note"), note)))
    return {**payload, "summary": summary, "note": noted}


def pending_change(
    messages: Sequence[BaseMessage], is_change: Callable[[str], bool] | None = None
) -> dict[str, Any] | None:
    """Everything proposed since the latest question, as one payload."""
    unique: list[dict[str, Any]] = []
    failed: list[str] = []
    for found in proposals_since_question(messages):
        # A later round only adds: the same change to the same record is a repeat.
        before = [target for kept in unique if (target := _target(kept))]
        for proposal in found:
            same = (proposal.get("tool"), proposal.get("args"))
            if _target(proposal) in before or any(
                (kept.get("tool"), kept.get("args")) == same for kept in unique
            ):
                continue
            unique.append(proposal)
    for found_messages in _rounds(messages):
        names = [m.name or "" for m in found_messages]
        # One that worked when it was tried again is not missing.
        for message in found_messages:
            if decode_proposal(_text(message)) is not None and message.name in failed:
                failed.remove(message.name)
        failed += [
            name
            for name, message in zip(names, found_messages, strict=True)
            if is_change
            and is_change(name)
            and decode_proposal(_text(message)) is None
            and _failed(message)
        ]
    if not unique:
        return None
    note = _left_out(len(failed), max(0, len(unique) - MAX_STEPS))
    steps = unique[:MAX_STEPS]
    if len(steps) == 1:
        only = {**steps[0], "actionId": steps[0].get("actionId") or cuid()}
        if note:
            return with_card_note(only, note)
        return only
    lines = [f"{n}. {step.get('summary') or ''}" for n, step in enumerate(steps, 1)]
    if note:
        lines.append(note)
    return {
        "actionId": cuid(),
        "tool": SEVERAL,
        "args": {},
        "summary": "\n\n".join([f"{len(steps)} changes", *lines]),
        "destructive": any(step.get("destructive") for step in steps),
        "steps": steps,
        **({"note": note} if note else {}),
    }


async def _run_step(
    run_one: RunOne, session: Any, name: str, args: dict[str, Any]
) -> dict[str, Any]:
    """One change inside its own savepoint, so a failure undoes only itself."""
    # A service may commit by itself, which ends the savepoint early.
    savepoint = await session.begin_nested() if session is not None else None
    try:
        result = await run_one(name, args)
    except ApiError as exc:
        result = {"ok": False, "error": str(exc), "tool": name}
    except Exception:
        logger.exception("astra step %s failed", name)
        result = {"ok": False, "error": "That action failed.", "tool": name}
    if savepoint is None or not savepoint.is_active:
        return result
    if not result.get("ok"):
        await savepoint.rollback()
        return result
    try:
        await savepoint.commit()
    except Exception:
        logger.exception("astra step %s could not be saved", name)
        return {"ok": False, "error": "That action failed.", "tool": name}
    return result


async def _run_steps(
    steps: list[dict[str, Any]], chosen: Any, run_one: RunOne, session: Any
) -> dict[str, Any]:
    checked = chosen if isinstance(chosen, list) and len(chosen) == len(steps) else None
    outcomes: list[dict[str, Any]] = []
    stopped = False
    for index, step in enumerate(steps):
        name = str(step.get("tool") or "")
        if stopped:
            outcomes.append({"tool": name, "status": NOT_RUN, "message": "Not run."})
            continue
        args = checked[index] if checked else step.get("args")
        result = await _run_step(
            run_one, session, name, args if isinstance(args, dict) else {}
        )
        if result.get("ok"):
            message, status = str(result.get("message") or "Done."), DONE
        else:
            message = str(result.get("error") or "That change could not be made.")
            status, stopped = FAILED, True
        outcomes.append({"tool": name, "status": status, "message": message})
    done = sum(1 for outcome in outcomes if outcome["status"] == DONE)
    head = (
        f"All {done} changes were made."
        if not stopped
        else f"{done} of {len(steps)} changes made. "
        "Astra stopped at the one that failed."
    )
    words = {DONE: "Done", FAILED: "Failed", NOT_RUN: ""}
    lines = [
        f"{n}. " + ": ".join(filter(None, (words[o["status"]], o["message"])))
        for n, o in enumerate(outcomes, 1)
    ]
    text = "\n".join([head, "", *lines])
    return {
        "ok": not stopped,
        "tool": SEVERAL,
        "message" if not stopped else "error": text,
        "headline": head,
        "steps": outcomes,
    }


async def run_pending(
    state: dict[str, Any], run_one: RunOne, session: Any
) -> dict[str, Any]:
    """Run the approved card: its one change, or its steps in order."""
    pending = state.get("pending_action") or {}
    decision = state.get("action_decision") or {}
    steps = steps_of(pending)
    if steps:
        return await _run_steps(steps, decision.get("steps"), run_one, session)
    name = pending.get("tool")
    if not isinstance(name, str) or not name:
        return {"ok": False, "error": "Missing action", "tool": name}
    chosen = decision.get("args")
    args = chosen if chosen is not None else pending.get("args")
    return await run_one(name, args if isinstance(args, dict) else {})
