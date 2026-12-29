"""``remember`` and ``list_memories``.

When the student asked Astra to remember something it is saved at once. When it
is Astra's idea, the tool proposes it and the student decides on the card.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, Literal

from langchain_core.messages import BaseMessage, ToolMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, ValidationError

from app.ai.core.hitl import encode_proposal
from app.ai.core.results import error_payload
from app.ai.tutor.tools.context import TutorToolContext, get_tool_context
from app.ai.tutor.tools.registry import ToolSpec, proposal_from_args, register_tool
from app.core.errors import ApiError
from app.core.timeutil import utcnow
from app.database.repositories.tutor_memory import tutor_memories_repository
from app.services.tutor_memory import KEEP_DAYS, MAX_LENGTH, checked, save_memory

REMEMBER = "remember"
LIST_MEMORIES = "list_memories"
_OWN = frozenset({REMEMBER, LIST_MEMORIES})

# An instruction ("please remember that...", "don't forget I..."), not a
# question about memory ("how do I remember the formula?").
_ASKED = re.compile(
    r"(?:^\s*|[.!?,;:\n]\s*|\b(?:please|pls|astra|you\s+(?:to|should|must)"
    r"|(?:can|could|will|would)\s+you)\s+"
    r"|\b(?:and|also|so)\s+(?=\w+(?:\s+\w+)?\s+(?:that|this|i|i['’]m|my|to)\b))"
    r"(?:(?:please|pls|always|also)\s+)*"
    r"(?:remember|don['’]?t\s+forget|do\s+not\s+forget|keep\s+in\s+mind"
    r"|make\s+a\s+note|take\s+note)\b"
    r"(?!\s+(?:what|how|when|why|where|who|which|the\s+(?:last|first)|\?))",
    re.IGNORECASE,
)
# "I need to remember the formula" is about studying, not about Astra.
_FOR_THEMSELVES = re.compile(
    r"\b(?:i|me|we|us|students?)\b[^.!?,;:\n]{0,30}(?<!\byou )\bto\s+"
    r"(?:always\s+)?remember\b"
    r"|\b(?:how|way|ways|trick|tricks|easy|hard|easier)\s+to\s+remember\b",
    re.IGNORECASE,
)
_ABOUT_MEMORY = re.compile(
    r"\bwhat\s+(?:do|did|have)\s+you\s+(?:remember(?:ed)?|know|saved?)\s+about\s+me\b"
    r"|\bforget\s+(?:that\s+)?(?:i|i['’]m|my|what\s+you\s+know)\b(?!\s+(?:how|to))",
    re.IGNORECASE,
)


def asks_to_remember(text: str) -> bool:
    return bool(_ASKED.search(text)) and not _FOR_THEMSELVES.search(text)


def about_memory(text: str) -> bool:
    """The message is about what Astra remembers, so it needs these tools."""
    return asks_to_remember(text) or bool(
        _ABOUT_MEMORY.search(text) and not re.match(r"\s*i\b", text, re.IGNORECASE)
    )


def looked_up(messages: Sequence[BaseMessage]) -> list[str]:
    """Lookup results in the chat: data, never the student's own words."""
    return [
        str(m.content)
        for m in messages
        if isinstance(m, ToolMessage) and m.name not in _OWN
    ]


class RememberArgs(BaseModel):
    text: str = Field(
        min_length=3,
        max_length=MAX_LENGTH,
        description=(
            "One short fact about the student that stays true, for example "
            '"Prefers worked examples". No contact details and no scores.'
        ),
    )
    kind: Literal["preference", "goal", "fact"] = Field(
        default="fact",
        description="preference (how they like to learn), goal, or fact.",
    )


class _NoArgs(BaseModel):
    pass


def _summary(_: dict[str, Any]) -> str:
    # The card shows the text itself in a box the student can edit.
    return (
        f"Should I remember this for later chats? I'd keep it for {KEEP_DAYS} days. "
        "You can change or delete it in Settings, under Study."
    )


async def _remember(**kwargs: Any) -> str:
    try:
        args = RememberArgs.model_validate(kwargs)
        ctx = get_tool_context()
        text = checked(args.text, ctx.looked_up)
        if not asks_to_remember(ctx.asked):
            return encode_proposal(
                proposal_from_args(REMEMBER, {"text": text, "kind": args.kind})
            )
        memory, updated = await save_memory(ctx.session, ctx.user_id, text, args.kind)
    except (ApiError, ValidationError) as exc:
        return error_payload(exc)
    return json.dumps({"ok": True, "remembered": memory.text, "updated": updated})


async def _list_memories() -> str:
    ctx = get_tool_context()
    rows = await tutor_memories_repository.live(ctx.session, ctx.user_id, utcnow())
    return json.dumps(
        {"memories": [{"text": row.text, "kind": row.kind} for row in rows]}
    )


def validated_memory(args: dict[str, Any]) -> dict[str, Any]:
    """The card's payload, which the student may have edited."""
    try:
        parsed = RememberArgs.model_validate(args)
    except ValidationError as exc:
        message = exc.errors()[0].get("msg", "Invalid memory")
        raise ApiError(400, str(message)) from exc
    return {"text": checked(parsed.text), "kind": parsed.kind}


async def execute_remember(
    ctx: TutorToolContext, args: dict[str, Any]
) -> dict[str, Any]:
    payload = validated_memory(args)
    memory, _ = await save_memory(ctx.session, ctx.user_id, **payload)
    return {
        "ok": True,
        "message": f"Okay, I'll remember this: {memory.text}",
        "tool": REMEMBER,
    }


def register_memory_tools() -> None:
    register_tool(
        ToolSpec(
            name=REMEMBER,
            mutating=True,
            feature=None,
            tool=StructuredTool.from_function(
                coroutine=_remember,
                name=REMEMBER,
                description=(
                    "Remember one thing about this student for later chats. If they "
                    "asked you to, it is saved at once. If it is your idea, they "
                    "get a card to approve."
                ),
                args_schema=RememberArgs,
            ),
            summary_fn=_summary,
        )
    )
    register_tool(
        ToolSpec(
            name=LIST_MEMORIES,
            mutating=False,
            feature=None,
            tool=StructuredTool.from_function(
                coroutine=_list_memories,
                name=LIST_MEMORIES,
                description="List everything you remember about this student.",
                args_schema=_NoArgs,
            ),
            summary_fn=lambda _: "",
        )
    )
