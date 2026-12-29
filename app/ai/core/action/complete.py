"""One look at the card before the person sees it: is every change on it?

Models often propose the first of several changes and stop. Asked "move them to
Standard and suspend them", the second change would then be lost without a word.
So when a request may hold more than one change, the model compares it with the
card once, and proposes what is missing. It costs one short call, only on a turn
that already ends in an approval.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from app.ai.core.action.steps import (
    MAX_STEPS,
    proposals_since_question,
    steps_of,
    with_card_note,
)
from app.ai.core.message_text import visible_assistant_text
from app.core.logger import logger

# Rounds of tools after the first proposal: one to look up, one to propose.
_MAX_EXTRA_ROUNDS = 2
_SHORT = 4
_JOINS = re.compile(
    r"\b(?:and|then|also|plus|both|all|each|every|too|well|two|three)\b|[,;&\n]",
    re.IGNORECASE,
)

Ask = Callable[..., Awaitable[AIMessage]]

_AGAIN = HumanMessage(
    content=(
        "<check>\nYou listed a part as MISSING. Call the tools for it now.\n</check>"
    )
)
_NOT_ALL = (
    "Part of what you asked for is not on this card, so ask for it again after this."
)


def _question(state: dict[str, Any]) -> str:
    for message in reversed(state.get("messages") or []):
        if isinstance(message, HumanMessage):
            return str(message.content)
    return ""


def may_hold_more(question: str) -> bool:
    """Whether a request could be for several changes. "Yes" and "do it" could:
    they answer an offer made earlier."""
    return bool(_JOINS.search(question)) or len(question.split()) <= _SHORT


def _extra_rounds(state: dict[str, Any]) -> int:
    """Tool rounds since the first proposal, or the limit once one added to it."""
    rounds = proposals_since_question(state.get("messages") or [])
    first = next((i for i, found in enumerate(rounds) if found), len(rounds))
    later = rounds[first + 1 :]
    return _MAX_EXTRA_ROUNDS if any(later) else len(later)


def _listed(number: int, step: dict[str, Any]) -> str:
    args = json.dumps(step.get("args") or {}, ensure_ascii=False, default=str)
    return f"{number}. {step.get('tool')} {args[:400]}"


def _note(state: dict[str, Any]) -> HumanMessage:
    pending = state.get("pending_action") or {}
    card = steps_of(pending) or [pending]
    listed = "\n".join(_listed(n, step) for n, step in enumerate(card, 1))
    return HumanMessage(
        content=(
            "<check>\nThis is an automatic check, not a message from the person. "
            f"Their request was:\n{_question(state)}\n\n"
            f"The approval card holds only these changes:\n{listed}\n\n"
            "Write one short line for each part of the request: the part, then "
            '"on the card", "not a change" or "MISSING". A part is MISSING when '
            "it asks for a change, or tells you something your instructions say "
            "to propose, and no change on the card does it. If a part is MISSING, "
            "also call the tools for it now, looking up anything you still need. "
            "Never repeat a change that is on the card, and never add one that "
            "no part asks for.\n</check>"
        )
    )


async def complete_card(state: dict[str, Any], ask: Ask) -> dict[str, Any]:
    """Tool calls for what the card is missing, or no update when it is whole."""
    pending = state.get("pending_action")
    if (
        not pending
        or len(steps_of(pending)) >= MAX_STEPS
        or not may_hold_more(_question(state))
        or _extra_rounds(state) >= _MAX_EXTRA_ROUNDS
    ):
        return {}
    note = _note(state)
    try:
        response = await ask(state, note)
        said = visible_assistant_text(response.content)
        missing = not response.tool_calls and "MISSING" in said
        if missing:
            response = await ask(state, note, AIMessage(content=said), _AGAIN)
    except Exception:
        # The card is still worth showing as it stands.
        logger.exception("checking an approval card failed")
        return {}
    if response.tool_calls:
        # The list was only for the check.
        calls = AIMessage(content="", tool_calls=response.tool_calls, id=response.id)
        return {"messages": [calls]}
    return {"pending_action": with_card_note(pending, _NOT_ALL)} if missing else {}


def route_after_complete(state: dict[str, Any]) -> str:
    messages = state.get("messages") or []
    last = messages[-1] if messages else None
    if isinstance(last, AIMessage) and last.tool_calls:
        return "action_tools"
    return "await_action_approval"
