"""What Astra sends a model only grows within a chat, older turns are summarised
once, and nothing on the way to an answer blocks or waits needlessly."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from app.ai.admin import graph as admin_graph
from app.ai.admin.context import AdminToolContext, set_admin_tool_context
from app.ai.admin.service import _graph_input as admin_input
from app.ai.admin.tools import tools_for as admin_tools_for
from app.ai.center_astra import graph as center_graph
from app.ai.center_astra.context import (
    CenterAstraContext,
    set_center_astra_context,
)
from app.ai.center_astra.service import _graph_input as center_input
from app.ai.core import guardrails, stream_control, titles
from app.ai.core import summary as summary_mod
from app.ai.core.action.console_graph import ConsoleRoute, open_areas
from app.ai.core.caching import conversation_cache, shared_tools, system_message
from app.ai.core.conversation import replace_last_answer, turn_messages
from app.ai.core.runs import AgentRun, RunLog
from app.ai.core.summary import compact, recent_messages
from app.ai.rag import rerank
from app.ai.tutor import graph as tutor_graph
from app.ai.tutor import sql_agent
from app.ai.tutor.graph import IntentRoute, RelevantDocuments
from app.ai.tutor.service import _graph_input as tutor_input
from app.core.config import settings


class Model:
    """Records every request. It has no ``invoke``, so a blocking call fails."""

    def __init__(self, routes: list | None = None, replies: list | None = None):
        self.calls: list[list] = []
        self.offered: list[list[str]] = []
        self.asked: list[str] = []
        self.routes = list(routes or [])
        self.replies = list(replies or [])
        self._tools: list[str] = []

    def bind_tools(self, tools):
        self._tools = [t.name for t in tools]
        return self

    def with_structured_output(self, _schema, **_kwargs):
        model = self

        class Router:
            async def ainvoke(self, messages):
                model.asked.append(messages[0]["content"])
                return model.routes.pop(0)

        return Router()

    async def ainvoke(self, messages, **_kwargs):
        self.calls.append(list(messages))
        self.offered.append(self._tools)
        if self.replies:
            return self.replies.pop(0)
        return AIMessage(content=f"answer {len(self.calls)}")


CONSOLES = pytest.mark.parametrize("name", ["admin", "center"])


def _console(name: str, monkeypatch, model: Model):
    if name == "admin":
        module, make_input = admin_graph, admin_input
        set_admin_tool_context(
            AdminToolContext(session=object(), admin_id="a", is_owner=True)  # type: ignore[arg-type]
        )
        graph = module.build_admin_graph(MemorySaver())
    else:
        module, make_input = center_graph, center_input
        set_center_astra_context(
            CenterAstraContext(
                session=object(),  # type: ignore[arg-type]
                center_id="c",
                tutor_id="t",
                is_owner=True,
                staff_role="OWNER",
            )
        )
        graph = module.build_center_astra_graph(MemorySaver())
    monkeypatch.setattr(module, "get_chat_model", lambda: model)
    monkeypatch.setattr(module, "get_grader_model", lambda: model)
    return graph, make_input


class Chat:
    config = {"configurable": {"thread_id": "t"}}

    def __init__(self, graph, make_input):
        self.graph, self.make_input, self.rows = graph, make_input, []

    async def say(self, text: str) -> dict:
        number = len(self.rows)
        row = SimpleNamespace(
            id=f"u{number}",
            role="user",
            content=text,
            created_at=datetime(2026, 12, 28, 19, 0, tzinfo=UTC),
        )
        self.rows.append(row)
        values = (await self.graph.aget_state(self.config)).values
        out = await self.graph.ainvoke(
            self.make_input(turn_messages(values, self.rows, row.id), text),
            self.config,
        )
        self.rows.append(
            SimpleNamespace(id=f"a{number}", role="assistant", content="answer")
        )
        return out


def _texts(messages) -> list:
    return [(m.type, m.content) for m in messages]


@CONSOLES
async def test_a_console_chat_keeps_its_tools_and_only_grows(name, monkeypatch):
    model = Model(routes=[ConsoleRoute(kind="work", areas=[])] * 2)
    chat = Chat(*_console(name, monkeypatch, model))
    first = "find a student" if name == "admin" else "show the results"
    for text in (first, "and the others?", "which one is best?"):
        await chat.say(text)
    assert len(model.calls) == 3
    assert model.offered[0] == model.offered[1] == model.offered[2]
    for shorter, longer in zip(model.calls, model.calls[1:], strict=False):
        assert _texts(longer)[: len(shorter)] == _texts(shorter)


async def test_the_router_reads_what_was_said_before(monkeypatch):
    model = Model(routes=[ConsoleRoute(kind="work", areas=["catalogue", "nope"])])
    chat = Chat(*_console("admin", monkeypatch, model))
    await chat.say("Which topics does Biology have?")
    assert model.asked == []  # the wording was enough
    out = await chat.say("what about chemistry?")
    assert len(model.asked) == 1
    assert "Which topics does Biology have?" in model.asked[0]
    assert out["domains"] == ["catalogue"]


async def test_a_greeting_with_a_request_is_work(monkeypatch):
    model = Model()
    chat = Chat(*_console("admin", monkeypatch, model))
    out = await chat.say("Hi, suspend Ada")
    assert (out["route"], out["domains"]) == ("work", ["students"])


async def test_a_failed_router_still_answers(monkeypatch):
    chat = Chat(*_console("admin", monkeypatch, Model()))
    out = await chat.say("hmm, tell me more")
    assert (out["route"], out["domains"]) == ("work", ["dashboard"])


def test_areas_close_only_when_the_tools_must_change_anyway():
    assert open_areas(["a", "b", "c"], ["a"]) == ["b", "c", "a"]
    assert open_areas(["a"], []) == ["a"]
    assert open_areas(["a", "b", "c"], ["d"]) == ["c", "d"]
    assert open_areas(["a", "b"], ["b", "d"]) == ["a", "b", "d"]
    assert open_areas(["a", "b", "c", "d"], ["d"]) == ["b", "c", "d"]


def _tutor(monkeypatch, model: Model):
    monkeypatch.setattr(settings, "typesafe_api_key", None)
    monkeypatch.setattr(settings, "reranker_model", "")
    monkeypatch.setattr(tutor_graph, "get_chat_model", lambda: model)
    monkeypatch.setattr(tutor_graph, "get_grader_model", lambda: model)
    searched: list[str] = []

    def search(query, **_kwargs):
        searched.append(query)
        docs = [
            Document(page_content=f"note {n} for {query}", metadata={"title": f"N{n}"})
            for n in (1, 2, 3)
        ]
        return [(doc, 0.1) for doc in docs]

    monkeypatch.setattr(tutor_graph, "similarity_search_with_score", search)
    thread = SimpleNamespace(
        subject_id=None, topic_id=None, question_id=None, lesson_id=None, user_id="u"
    )
    graph = tutor_graph.build_tutor_graph(MemorySaver())
    return Chat(graph, lambda m, q: tutor_input(thread, m, q)), searched  # type: ignore[arg-type]


async def test_a_follow_up_is_searched_as_a_full_question(monkeypatch):
    model = Model(
        routes=[
            IntentRoute(route="rag", query="ignored: nothing was said before"),
            RelevantDocuments(relevant=[2]),
            IntentRoute(route="rag", query="Example of diffusion"),
            RelevantDocuments(relevant=[1, 9]),
        ]
    )
    chat, searched = _tutor(monkeypatch, model)
    await chat.say("Explain osmosis and diffusion")
    await chat.say("an instance of the second one?")
    assert searched == ["Explain osmosis and diffusion", "Example of diffusion"]
    # One routing call and one grading call a turn, however many documents.
    assert len(model.asked) == 4
    first, second = model.calls
    assert "note 2" in first[-1].content and "note 1" not in first[-1].content
    # Sources stay with the question they were found for.
    assert "<sources>" in second[-1].content
    assert all("<sources>" not in str(m.content) for m in second[1:-1])
    assert _texts(second)[: len(first) - 1] == _texts(first)[:-1]
    assert "Monday 28 December 2026, 20:00" in second[1].content


async def test_failed_grading_keeps_the_closest_documents(monkeypatch):
    model = Model(routes=[IntentRoute(route="rag", query="x")])
    chat, _ = _tutor(monkeypatch, model)
    await chat.say("Explain osmosis")
    assert "note 1" in model.calls[0][-1].content


async def test_what_is_known_about_a_student_is_noted_once(monkeypatch):
    model = Model(
        routes=[
            IntentRoute(route="rag", query="a"),
            RelevantDocuments(relevant=[]),
            IntentRoute(route="rag", query="b"),
            RelevantDocuments(relevant=[]),
        ]
    )
    monkeypatch.setattr(settings, "rag_max_rewrite_loops", 0)
    chat, _ = _tutor(monkeypatch, model)

    async def recall(*_args):
        return ["Sits WAEC in May"], ["Sits WAEC in May"]

    monkeypatch.setattr(tutor_graph, "recall", recall)
    context = SimpleNamespace(session=AsyncMock(), user_id="u")
    monkeypatch.setattr(tutor_graph, "peek_tool_context", lambda: context)
    await chat.say("Explain osmosis")
    await chat.say("Explain mitosis")
    answers = [c for c in model.calls if len(c) > 1]
    assert "Sits WAEC in May" in answers[0][-1].content
    whole = "".join(str(m.content) for m in answers[1])
    assert whole.count("Sits WAEC in May") == 1


# ---- summaries


def _long_chat(turns: int, size: int = 1200) -> list:
    out: list = []
    for n in range(turns):
        out.append(HumanMessage(content=f"question {n}", id=f"u{n}"))
        out.append(AIMessage(content=f"answer {n} " + "x" * size, id=f"a{n}"))
    return out


async def test_older_turns_are_summarised_once(monkeypatch):
    monkeypatch.setattr(settings, "astra_compact_after_tokens", 3000)
    model = Model(replies=[AIMessage(content="S1"), AIMessage(content="S2")])
    state: dict = {"messages": _long_chat(12)}
    state |= await compact(state, lambda: model)
    kept = recent_messages(state)
    assert isinstance(kept[0], HumanMessage) and kept[0].id == state["summary_from"]
    assert len(kept) >= 4
    assert "question 0" in model.calls[0][0]["content"]
    # Nothing new to fold in, so no second call.
    assert await compact(state, lambda: model) == {}

    state["messages"] = [
        *state["messages"],
        *[m.model_copy(update={"id": f"n{m.id}"}) for m in _long_chat(10)],
    ]
    state |= await compact(state, lambda: model)
    second = model.calls[1][0]["content"]
    assert "S1" in second and "question 0 " not in second.split("New turns:")[0]
    assert "Astra: answer 0 x" in second  # the new chat's first turn
    assert second.count("User: question 0") == 1
    assert state["summary"] == "S2"


async def test_a_short_chat_is_not_summarised():
    assert await compact({"messages": _long_chat(3, 50)}, lambda: Model()) == {}


async def test_a_failed_summary_loses_nothing_and_stays_bounded(monkeypatch):
    monkeypatch.setattr(settings, "astra_compact_after_tokens", 1500)
    monkeypatch.setattr(settings, "astra_history_max_tokens", 2000)

    class Broken:
        async def ainvoke(self, _messages):
            raise RuntimeError("down")

    state = {"messages": _long_chat(20)}
    assert await compact(state, Broken) == {}
    kept = recent_messages(state)
    assert isinstance(kept[0], HumanMessage)
    assert summary_mod.estimate_tokens(kept) <= 2000


async def test_a_summary_reaches_the_model_and_the_old_turns_do_not(monkeypatch):
    monkeypatch.setattr(settings, "astra_compact_after_tokens", 1500)
    big = [AIMessage(content=f"answer {n} " + "x" * 2000) for n in range(4)]
    model = Model(replies=[*big[:4]])
    chat = Chat(*_console("admin", monkeypatch, model))
    summaries: list = []

    class Grader(Model):
        async def ainvoke(self, messages, **_kwargs):
            summaries.append(messages)
            return AIMessage(content="They asked about students first.")

    monkeypatch.setattr(admin_graph, "get_grader_model", lambda: Grader())
    for n in range(5):
        await chat.say(f"student {n}")
    assert summaries
    last = model.calls[-1]
    assert "They asked about students first." in last[0].content
    assert "student 0" not in "".join(str(m.content) for m in last[1:])


# ---- caching


def test_claude_is_told_what_to_store_and_other_models_get_plain_text():
    claude = ChatAnthropic(model_name="claude-sonnet-5-6", api_key="x")  # type: ignore[call-arg]
    marked = system_message(claude, "fixed", "summary")
    assert [("cache_control" in block) for block in marked.content] == [True, False]
    tools = admin_tools_for(["students"], is_owner=True)
    bound = claude.bind_tools(shared_tools(claude, tools))
    payload = claude._get_request_payload(
        [marked, HumanMessage(content="hi")],
        **bound.kwargs,  # type: ignore[attr-defined]
        **conversation_cache(claude),
    )
    assert "cache_control" in payload["tools"][-1]
    assert payload["tools"][-1]["name"] == tools[-1].name
    assert "cache_control" in payload["system"][0]
    assert payload["cache_control"] == {"type": "ephemeral"}

    plain = system_message(object(), "fixed", "summary")
    assert plain.content == "fixed\n\nsummary"
    assert shared_tools(object(), tools) == tools
    assert conversation_cache(object()) == {}


# ---- less waiting


async def test_the_curriculum_lookup_does_not_block(monkeypatch):
    model = Model()
    monkeypatch.setattr(sql_agent, "_build_tools", lambda: [])
    monkeypatch.setattr(sql_agent, "get_chat_model", lambda _name: model)
    monkeypatch.setattr(sql_agent, "_sql_graph", None)
    text = await sql_agent.run_sql_agent("Its topics?", recent="User: Biology?")
    assert text == "answer 1"
    assert "Biology?" in model.calls[0][-1].content


async def test_a_round_of_tool_calls_is_screened_together(monkeypatch):
    running = most = 0

    async def screen(**_kwargs):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return guardrails.GuardDecision(action="block", side="tool", source="test")

    monkeypatch.setattr(guardrails, "guard_tool_payload", screen)
    calls = [{"name": f"t{n}", "args": {}, "id": f"c{n}"} for n in range(3)]
    out = await guardrails.run_guarded_tools(
        {"messages": [AIMessage(content="", tool_calls=calls)]}, []
    )
    assert most == 3
    assert [m.tool_call_id for m in out["messages"]] == ["c0", "c1", "c2"]


async def test_a_blocked_answer_is_replaced_in_the_state(monkeypatch):
    chat = Chat(*_console("admin", monkeypatch, Model()))
    await chat.say("find a student")
    await replace_last_answer(chat.graph, chat.config, "Safe reply")
    snapshot = await chat.graph.aget_state(chat.config)
    assert [m.content for m in snapshot.values["messages"]] == [
        "find a student",
        "Safe reply",
    ]
    assert snapshot.next == ()
    out = await chat.say("find another student")
    assert len(out["messages"]) == 4


class _Log(RunLog):
    def __init__(self, run):
        super().__init__("t", run)
        self.writes: list = []

    async def _write(self, *, active_run, run_events):
        await asyncio.sleep(0)
        self.writes.append(None if run_events is None else len(run_events))


async def test_the_event_log_is_written_in_batches(monkeypatch):
    monkeypatch.setattr("app.ai.core.runs._LOG_EVERY_SECONDS", 0.02)
    run = AgentRun("r", "u", "t")
    log = _Log(run)
    for n in range(50):
        await run.publish("token", {"text": str(n)})
        await log.note()
    assert log.writes == []
    await asyncio.sleep(0.05)
    assert log.writes == [50]
    await run.publish("token", {"text": "last"})
    await log.note()
    await run.publish("done", {})
    await log.note(force=True)
    assert log.writes == [50, 52]
    await log.note()
    await log.clear()
    await asyncio.sleep(0.05)
    assert log.writes == [50, 52, None]


async def test_a_stop_on_another_worker_is_heard_without_blocking(monkeypatch):
    stream_control.reset_for_tests()
    monkeypatch.setattr(settings, "upstash_redis_rest_url", "http://redis.test")
    monkeypatch.setattr(settings, "upstash_redis_rest_token", "x")
    monkeypatch.setattr(stream_control, "_REDIS_CHECK_EVERY", 0.01)
    sent: list = []

    def redis(*args):
        sent.append(args)
        return "s1" if args[0] == "GET" and "cancel" in str(args[1]) else None

    monkeypatch.setattr(stream_control, "_redis_cmd", redis)
    stream_control.begin_stream("t", "s1")
    assert stream_control.should_stop("t", "s1") is False
    assert sent == []  # asking never leaves the process
    await asyncio.wait_for(stream_control.watch_for_stop("t", "s1"), 2)
    assert stream_control.should_stop("t", "s1") is True


async def test_a_title_is_written_beside_the_answer(monkeypatch):
    saved: list = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def execute(self, statement):
            saved.append(statement.compile().params["title"])

        async def commit(self):
            return None

    monkeypatch.setattr(titles, "async_session", Session)
    monkeypatch.setattr(titles, "_WAIT_SECONDS", 0.02)
    from app.database.models.chat import ChatThread

    async def write(_text):
        return "Osmosis basics"

    async def slow(_text):
        await asyncio.sleep(5)
        return "too late"

    new = SimpleNamespace(id="t", title="New chat")
    writer = titles.TitleWriter(ChatThread, new, "Explain osmosis", write)
    assert await writer.finish() == "Osmosis basics"
    assert await writer.finish() is None
    late = titles.TitleWriter(ChatThread, new, "Explain osmosis", slow)
    assert await late.finish() == "Explain osmosis"
    named = SimpleNamespace(id="t", title="Mine")
    assert await titles.TitleWriter(ChatThread, named, "x", write).finish() is None
    assert saved == ["Osmosis basics", "Explain osmosis"]


def test_a_reranker_that_cannot_load_is_not_tried_again(monkeypatch):
    tried: list = []

    def broken(model):
        tried.append(model)
        raise RuntimeError("404")

    monkeypatch.setattr(rerank, "_flashrank", broken)
    monkeypatch.setattr(rerank, "_unavailable", set())
    monkeypatch.setattr(settings, "reranker_model", "no-such-model")
    docs = [Document(page_content=str(n)) for n in range(6)]
    for _ in range(3):
        assert rerank.rerank_documents("q", docs, top_k=2) == docs[:2]
    assert tried == ["no-such-model"]


def test_a_large_lookup_is_shortened_once_it_is_old():
    def turn(n: int) -> list:
        call = {"name": "t", "args": {}, "id": f"c{n}"}
        return [
            HumanMessage(content="q", id=f"u{n}"),
            AIMessage(content="", tool_calls=[call]),
            ToolMessage(content="r" * 5000, tool_call_id=f"c{n}", name="t"),
            AIMessage(content="done"),
        ]

    messages = [*turn(0), *turn(1)]
    assert recent_messages({"messages": messages}) == messages
    messages += turn(2)
    kept = recent_messages({"messages": messages})
    assert [len(str(m.content)) > 1000 for m in kept if m.type == "tool"] == [
        False,
        True,
        True,
    ]
    assert "look it up again" in kept[2].content
    assert kept[2].tool_call_id == "c0"
    assert len(str(messages[2].content)) == 5000  # what is stored is untouched
