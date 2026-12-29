"""Several changes on one approval card, in every Astra."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.ai.admin.proposals import public_proposal, resume_command
from app.ai.admin.tools import ensure_admin_tools
from app.ai.core.action.complete import complete_card, route_after_complete
from app.ai.core.action.steps import MAX_STEPS, SEVERAL, pending_change, run_pending
from app.ai.core.genui.components import proposal_outcome, proposal_surface
from app.ai.core.hitl import encode_proposal
from app.ai.core.proposals import step_details
from app.core.errors import ApiError


def _proposal(user: str, *, destructive: bool = False) -> str:
    return encode_proposal(
        {
            "tool": "set_student_tier",
            "args": {"userId": user, "tier": "PREMIUM"},
            "summary": f"Move {user} to Premium",
            "destructive": destructive,
        }
    )


def _round(*contents: str) -> list:
    return [
        HumanMessage(content="Do these"),
        AIMessage(content=""),
        *(
            ToolMessage(content=text, tool_call_id=str(i), name="set_student_tier")
            for i, text in enumerate(contents)
        ),
    ]


class Savepoints:
    """A session that remembers which steps were kept."""

    def __init__(self) -> None:
        self.log: list[str] = []

    async def begin_nested(self):
        async def commit():
            self.log.append("kept")

        async def rollback():
            self.log.append("undone")

        return SimpleNamespace(is_active=True, commit=commit, rollback=rollback)


def test_one_change_keeps_the_shape_it_had():
    pending = pending_change(_round(_proposal("ada")))
    assert pending is not None
    assert set(pending) == {"actionId", "tool", "args", "summary", "destructive"}
    assert "steps" not in public_proposal(pending, None)


def test_every_change_reaches_the_card_in_order():
    pending = pending_change(
        _round(_proposal("ada"), _proposal("bola", destructive=True), _proposal("ada"))
    )
    assert pending is not None
    assert pending["tool"] == SEVERAL
    assert pending["destructive"] is True
    # The repeat is dropped.
    assert [s["args"]["userId"] for s in pending["steps"]] == ["ada", "bola"]
    card = public_proposal(pending, None)
    assert [s["summary"] for s in card["steps"]] == [
        "Move ada to Premium",
        "Move bola to Premium",
    ]
    assert "args" not in card["steps"][0]
    component = proposal_surface(card)[0]["createSurface"]["components"][1]
    assert len(component["steps"]) == 2


def test_the_card_says_what_is_not_on_it():
    refused = json.dumps({"ok": False, "error": "Invalid arguments"})
    pending = pending_change(_round(_proposal("ada"), refused), lambda name: True)
    assert pending is not None
    assert "could not be prepared" in pending["summary"]
    # A failed lookup is not a change.
    pending = pending_change(_round(_proposal("ada"), refused), lambda name: False)
    assert pending is not None
    assert pending["summary"] == "Move ada to Premium"
    many = [_proposal(f"s{i}") for i in range(MAX_STEPS + 2)]
    pending = pending_change(_round(*many))
    assert pending is not None
    assert len(pending["steps"]) == MAX_STEPS
    assert "2 more are not included" in pending["note"]


async def test_a_failure_stops_the_steps_after_it():
    pending = pending_change(_round(*(_proposal(n) for n in ("ada", "bola", "chi"))))
    assert pending is not None
    ran: list[str] = []

    async def run_one(name: str, args: dict) -> dict:
        ran.append(args["userId"])
        if args["userId"] == "bola":
            return {"ok": False, "error": "Student not found", "tool": name}
        return {"ok": True, "message": "Updated that student's tier.", "tool": name}

    session = Savepoints()
    result = await run_pending({"pending_action": pending}, run_one, session)
    assert ran == ["ada", "bola"]
    assert session.log == ["kept", "undone"]
    assert result["ok"] is False
    assert [s["status"] for s in result["steps"]] == ["done", "failed", "not_run"]
    assert "1 of 3 changes made" in result["error"]

    surface = proposal_surface(public_proposal(pending, None))
    update = proposal_outcome(surface, approved=True, result=result, tool=SEVERAL)
    card = update[0]["updateComponents"]["components"][0]
    assert card["status"] == "failed"
    assert [s["status"] for s in card["steps"]] == ["done", "failed", "not_run"]


async def test_an_unexpected_error_is_a_failed_step():
    pending = pending_change(_round(_proposal("ada"), _proposal("bola")))

    async def run_one(name: str, args: dict) -> dict:
        raise RuntimeError("secret detail")

    result = await run_pending({"pending_action": pending}, run_one, Savepoints())
    assert "secret detail" not in json.dumps(result)
    assert [s["status"] for s in result["steps"]] == ["failed", "not_run"]


def test_steps_are_checked_again_on_approval_and_cannot_be_edited():
    ensure_admin_tools()
    pending = pending_change(_round(_proposal("ada"), _proposal("bola")))
    assert pending is not None
    assert resume_command(pending, False, None) == {"approved": False}
    approved = resume_command(pending, True, None)
    assert [s["userId"] for s in approved["steps"]] == ["ada", "bola"]
    with pytest.raises(ApiError):
        resume_command(pending, True, {"userId": "someone-else"})


def test_a_full_card_still_draws():
    steps = [
        {"tool": "x", "args": {"n": n}, "summary": "word " * 400} for n in range(10)
    ]
    pending = pending_change(_round(*(encode_proposal(s) for s in steps)))
    assert pending is not None
    assert proposal_surface(public_proposal(pending, None))


def test_each_step_shows_what_it_will_write():
    """A card of several changes has no inputs, so the text must be on it."""
    from app.ai.center_astra.proposals import public_proposal as center_public
    from app.ai.tutor.proposals import public_proposal as tutor_public

    def card(public, *steps):
        shown = public(
            {
                "actionId": "a",
                "summary": "2",
                "tool": SEVERAL,
                "args": {},
                "steps": list(steps),
            },
            "cp",
        )
        surface = proposal_surface(shown)
        [saved] = [
            part["steps"]
            for message in surface
            for part in message.get("createSurface", {}).get("components", [])
            if part["component"] == "ActionProposal"
        ]
        assert [s.get("details") for s in saved] == [
            s.get("details") for s in shown["steps"]
        ]
        return [s.get("details") for s in shown["steps"]]

    memory = {"tool": "remember", "args": {"text": "Weak at waves", "kind": "fact"}}
    [details] = card(tutor_public, memory)
    assert "Weak at waves" in [d["value"] for d in details]

    ensure_admin_tools()
    status = {
        "tool": "set_student_status",
        "args": {"userId": "u1", "isActive": False, "reason": "Malpractice"},
    }
    gone = {"tool": "delete_questions", "args": {"ids": ["q1", "q2"]}}
    first, second = card(public_proposal, status, gone)
    assert [d["value"] for d in first] == ["No", "Malpractice"]
    assert second == [{"label": "Number of records", "value": "2"}]

    advice = {"tool": "draft_recommendation", "args": {"message": "Revise waves"}}
    [details] = card(center_public, advice)
    assert "Revise waves" in [d["value"] for d in details]


# --- the look at the card before it is shown --------------------------------


def _call(name: str = "x") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": {}, "id": "9"}])


async def _checked(messages: list, reply: AIMessage) -> tuple[dict, list]:
    asked: list = []

    async def ask(state, *notes):
        asked.append(notes[0])
        return reply

    state = {"messages": messages, "pending_action": pending_change(messages)}
    return await complete_card(state, ask), asked


async def test_a_missing_change_is_added_before_the_card_is_shown():
    messages = _round(_proposal("ada"))
    messages[0] = HumanMessage(content="Move Ada to Premium and suspend her")
    update, asked = await _checked(messages, _call())
    assert update["messages"][0].tool_calls
    assert '"userId": "ada"' in asked[0].content
    assert route_after_complete({"messages": [*messages, *update["messages"]]}) == (
        "action_tools"
    )
    # The added change joins the first, and the card is not checked again.
    more = [
        *messages,
        _call(),
        ToolMessage(content=_proposal("ben"), tool_call_id="9", name="x"),
    ]
    pending = pending_change(more)
    assert pending is not None
    assert [s["args"]["userId"] for s in pending["steps"]] == ["ada", "ben"]
    update, asked = await _checked(more, _call())
    assert (update, asked) == ({}, [])


async def test_a_whole_card_goes_straight_to_the_person():
    messages = _round(_proposal("ada"))
    messages[0] = HumanMessage(content="Move Ada to Premium and tell me when done")
    update, asked = await _checked(messages, AIMessage(content="complete"))
    assert (update, len(asked)) == ({}, 1)
    assert route_after_complete({"messages": messages}) == "await_action_approval"
    # A request for one plain change does not pay for the check.
    messages[0] = HumanMessage(content="Move the student Ada to Premium today")
    assert (await _checked(messages, _call()))[1] == []


def test_a_repeat_or_a_retried_change_is_not_counted_twice():
    again = encode_proposal(
        {
            "tool": "set_student_tier",
            "args": {"userId": "ada", "tier": "PREMIUM", "reason": "asked"},
            "summary": "Again",
        }
    )
    messages = [
        *_round('{"ok": false, "error": "no"}'),
        _call(),
        ToolMessage(
            content=_proposal("ada"), tool_call_id="9", name="set_student_tier"
        ),
        _call(),
        ToolMessage(content=again, tool_call_id="9", name="set_student_tier"),
    ]
    pending = pending_change(messages, lambda name: True)
    assert pending is not None
    assert pending["tool"] == "set_student_tier"
    assert pending["summary"] == "Move ada to Premium"
    # An earlier question's proposal is never brought back.
    assert pending_change([*messages, HumanMessage(content="hi")]) is None


async def test_a_change_that_cannot_be_added_is_admitted_on_the_card():
    messages = _round(_proposal("ada"))
    messages[0] = HumanMessage(content="Move Ada to Premium and suspend her")
    update, asked = await _checked(messages, AIMessage(content="suspend her: MISSING"))
    assert len(asked) == 2
    card = update["pending_action"]
    assert card["summary"].startswith("Move ada to Premium\n\nPart of what you asked")
    assert "messages" not in update


def test_a_step_shows_readable_arguments_and_no_raw_ids():
    args = {"userId": "stu2", "tier": "STANDARD", "questionIds": ["a", "b"]}
    assert step_details(args, None, show_args=True) == [
        {"label": "Tier", "value": "STANDARD"},
        {"label": "Number of questions", "value": "2"},
    ]
