"""Astra says only what its lookups said: cut lists give their real size, slow
or endless lookups are ended, and figures with no source are fixed or flagged."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph import START, MessagesState, StateGraph
from pydantic import BaseModel, ValidationError

from app.ai.admin.surfaces import admin_surface_for_tool
from app.ai.core.action import route_after_action_agent, tool_calls
from app.ai.core.action.tool_calls import ask_with_tools, run_calls
from app.ai.core.grounding import check_figures, figure_notice, ungrounded
from app.ai.core.results import LOOKUP_FAILED, dumps, error_text
from app.ai.core.run_record import failure_code, record_run
from app.ai.core.stream_events import ToolTracker, interpret_graph_event
from app.ai.core.streaming import within
from app.ai.tutor.tools.agent import check_figures_node
from app.core.errors import ApiError

STUDENTS = [
    {"id": f"s{n}", "firstName": "Ada", "lastName": f"N{n}", "email": f"s{n}@x.ng"}
    for n in range(214)
]


# --- results -----------------------------------------------------------------


def test_a_cut_list_says_how_long_it_really_was():
    out = json.loads(dumps({"students": STUDENTS}))
    shown = len(out["students"])
    assert shown < 214
    assert out["showing"] == {"students": f"{shown} of 214"}


def test_a_page_says_the_total_behind_it():
    page = {"students": STUDENTS[:20], "pagination": {"total": 214, "page": 1}}
    assert json.loads(dumps(page))["showing"] == {"students": "20 of 214"}


def test_a_whole_list_says_nothing_extra():
    page = {"students": STUDENTS[:3], "pagination": {"total": 3}}
    assert "showing" not in json.loads(dumps(page))


def test_a_bare_list_and_a_huge_result_stay_valid_json():
    assert json.loads(dumps(STUDENTS))["showing"]["items"].endswith("of 214")
    huge = {"rows": [{"text": "x" * 5000, "n": n} for n in range(500)]}
    text = dumps(huge)
    assert len(text) <= 8000
    assert json.loads(text)["showing"]["rows"].endswith("of 500")


def test_a_cut_list_still_draws_its_card():
    data = {"students": STUDENTS, "pagination": {"total": 214}}
    assert admin_surface_for_tool("search_students", dumps(data))


def test_secrets_never_reach_the_model():
    assert "hunter2" not in dumps({"user": {"passwordHash": "hunter2", "id": "u"}})


def test_errors_are_worded_for_the_reader():
    class Args(BaseModel):
        days: int

    with pytest.raises(ValidationError) as bad:
        Args(days="soon")  # type: ignore[arg-type]
    assert error_text(ApiError(404, "Student not found")) == "Student not found"
    assert "days" in error_text(bad.value)
    assert "too long" in error_text(TimeoutError())
    secret = error_text(RuntimeError('relation "User" does not exist'))
    assert secret == LOOKUP_FAILED


# --- limits ------------------------------------------------------------------


async def _run(tools: list, names: list[str], session) -> list:
    """The calls as a graph node makes them."""

    async def node(state):
        return await run_calls(tools, state, session)

    graph = StateGraph(MessagesState)
    graph.add_node("tools", node)
    graph.add_edge(START, "tools")
    before = _calls(*names)
    out = await graph.compile().ainvoke(before)
    return out["messages"][len(before["messages"]) :]


def _calls(*names: str) -> dict:
    return {
        "messages": [
            HumanMessage(content="go"),
            AIMessage(
                content="",
                tool_calls=[
                    {"name": n, "args": {}, "id": f"c{i}"} for i, n in enumerate(names)
                ],
            ),
        ]
    }


@tool
async def slow() -> str:
    """Slow."""
    await asyncio.sleep(5)
    return "late"


@tool
async def quick() -> str:
    """Quick."""
    return '{"n": 1}'


@tool
async def broken() -> str:
    """Broken."""
    raise RuntimeError("password=abc at db.internal")


async def test_a_slow_lookup_is_ended_and_the_next_one_still_runs(monkeypatch):
    monkeypatch.setattr(tool_calls, "TOOL_SECONDS", 0.05)
    session = AsyncMock()
    late, fine = await _run([slow, quick], ["slow", "quick"], session)
    assert (late.status, fine.status) == ("error", "success")
    assert "too long" in late.content
    session.rollback.assert_awaited_once()
    session.commit.assert_awaited_once()


async def test_a_failed_lookup_keeps_internal_text_from_the_model():
    session = AsyncMock()
    out = await _run([broken], ["broken"], session)
    assert out[0].content == LOOKUP_FAILED
    session.rollback.assert_awaited_once()


async def test_lookups_stop_when_the_answers_time_is_used_up():
    async with record_run("admin", "message") as record:
        record.tool_seconds = tool_calls.ANSWER_TOOL_SECONDS
        out = await _run([quick], ["quick"], AsyncMock())
    assert out[0].content == tool_calls.NO_TIME_LEFT


class Eager:
    """Always wants another lookup."""

    def __init__(self) -> None:
        self.asked: list = []

    def bind_tools(self, _tools):
        return self

    async def ainvoke(self, messages, **_):
        self.asked = messages
        return AIMessage(
            content="So far, 3.", tool_calls=[{"name": "quick", "args": {}, "id": "z"}]
        )


async def test_after_eight_rounds_the_model_must_answer():
    said: list = [HumanMessage(content="old"), HumanMessage(content="go")]
    for n in range(tool_calls.MAX_ROUNDS):
        said.append(
            AIMessage(
                content="", tool_calls=[{"name": "quick", "args": {}, "id": str(n)}]
            )
        )
        said.append(ToolMessage(content="{}", tool_call_id=str(n)))
    model = Eager()
    before = await ask_with_tools(model, [quick], said[:-2], said=said[:-2])
    assert before.tool_calls
    after = await ask_with_tools(model, [quick], said, said=said)
    assert not after.tool_calls
    assert after.content == "So far, 3."
    assert "Do not call a tool" in model.asked[-1].content


def test_a_lookup_that_was_cut_off_shows_as_failed():
    tools = ToolTracker()
    tools.start("tool:1", "list_students")
    frames = interpret_graph_event(
        {"event": "on_chain_end", "name": "action_tools", "run_id": "n", "data": {}},
        tools,
    )
    assert [f["phase"] for _, f in frames] == ["failed"]


async def test_a_run_that_takes_too_long_is_ended():
    closed = []

    async def forever():
        try:
            while True:
                yield 1
                await asyncio.sleep(0.01)
        finally:
            closed.append(True)

    with pytest.raises(TimeoutError) as caught:
        async for _ in within(forever(), 0.1):
            pass
    assert failure_code(caught.value) == "TIMEOUT"
    assert closed


def test_refused_runs_have_their_own_codes():
    assert failure_code(ApiError(409, "x", code="RUN_ACTIVE")) == "RUN_ACTIVE"
    assert failure_code(ApiError(409, "No action waiting")) == "ACTION_SETTLED"
    assert failure_code(RuntimeError()) == "RUN_FAILED"


# --- figures -----------------------------------------------------------------

RESULT = json.dumps(
    {
        "students": [{"n": 1}, {"n": 2}],
        "showing": {"students": "30 of 214"},
        "active": 150,
        "rate": 0.7009,
        "revenueKobo": 4500000,
        "since": "2026-09-01T00:00:00Z",
    }
)


@pytest.mark.parametrize(
    "answer",
    [
        "There are 214 students and 150 are active (70.1%).",
        "Revenue was ₦45,000 since September 2026.",
        "150 of 214 are active, so 64 are not.",
        "1. Open the list\n2. Pick one of the 3 filters",
    ],
)
def test_figures_with_a_source_pass(answer):
    assert ungrounded(answer, [RESULT]) == []


def test_an_invented_figure_is_named():
    assert ungrounded("There are 214 students, 87 at risk.", [RESULT]) == ["87"]


class Rewriter:
    def __init__(self, text: str) -> None:
        self.text, self.calls = text, 0

    async def ainvoke(self, _messages, **_):
        self.calls += 1
        return AIMessage(content=self.text)


def _answered(answer: str, tool_name: str = "list_students") -> dict:
    return {
        "messages": [
            HumanMessage(content="How many students?"),
            ToolMessage(content=RESULT, tool_call_id="1", name=tool_name),
            AIMessage(content=answer, id="a1"),
        ]
    }


async def test_an_invented_figure_is_rewritten_in_place():
    model = Rewriter("There are 214 students.")
    out = await check_figures(_answered("There are 387 students."), lambda: model)
    assert out["messages"][0].id == "a1"
    assert out["messages"][0].content == "There are 214 students."
    assert out["unverified"] == [] and figure_notice(out) == []


async def test_a_figure_that_stays_wrong_is_kept_with_a_notice():
    model = Rewriter("There are 388 students.")
    async with record_run("admin", "message") as record:
        out = await check_figures(_answered("There are 387 students."), lambda: model)
        assert record.unverified is True
    assert "messages" not in out
    assert model.calls == 1
    assert figure_notice(out) == [{"kind": "figureCheck", "figures": ["387"]}]


async def test_a_good_answer_costs_no_model_call():
    model = Rewriter("")
    assert await check_figures(_answered("214 in all."), lambda: model) == {}
    assert model.calls == 0


async def test_a_rewrite_that_only_cuts_the_figure_out_is_refused():
    model = Rewriter("There are  students.")
    out = await check_figures(_answered("There are 387 students."), lambda: model)
    assert "messages" not in out
    assert out["unverified"] == ["387"]


async def test_a_limit_from_a_tools_own_rules_is_a_source(monkeypatch):
    model = Rewriter("")
    monkeypatch.setattr("app.ai.tutor.tools.agent.get_chat_model", lambda: model)
    state = {
        "messages": [
            HumanMessage(content="How many subjects can a plan have?"),
            AIMessage(content="Between 1 and 20 subjects.", id="a"),
        ]
    }
    assert await check_figures_node(state) == {}
    assert model.calls == 0


async def test_worked_maths_is_left_alone():
    state = _answered("So 17 × 23 = 391.", tool_name="search_study_material")
    assert await check_figures_node(state) == {}


async def test_study_advice_is_not_an_invented_figure(monkeypatch):
    model = Rewriter("")
    monkeypatch.setattr("app.ai.tutor.tools.agent.get_chat_model", lambda: model)
    assert await check_figures_node(_answered("Try 45 minutes on weak topics.")) == {}


@pytest.mark.parametrize("name", ["admin", "center", "student"])
def test_every_astra_checks_figures_before_it_finishes(name):
    from app.ai.admin.graph import build_admin_graph
    from app.ai.center_astra.graph import build_center_astra_graph
    from app.ai.tutor.graph import build_tutor_graph

    build = {
        "admin": build_admin_graph,
        "center": build_center_astra_graph,
        "student": build_tutor_graph,
    }[name]
    edges = build(None).builder.edges
    answered = {"messages": [AIMessage(content="done")]}
    assert route_after_action_agent(answered) == "check_figures"
    assert ("check_figures", "action_outcome") in edges


def test_notices_are_only_for_unmatched_figures():
    assert figure_notice(None) == []
    assert figure_notice(SimpleNamespace(get=lambda _k: [])) == []
