"""The search tool that grounds quizzes, and the routing that reaches it."""

from __future__ import annotations

import json
from types import SimpleNamespace

from app.ai.tutor import graph as tutor_graph
from app.ai.tutor.prompts import ACTION_A2UI_ADDENDUM
from app.ai.tutor.tools import material


def _doc(text: str, source: str = "question", title: str = "WAEC 2019 Q4"):
    return SimpleNamespace(
        page_content=text,
        metadata={"source_type": source, "title": title, "doc_id": "SECRET-ID"},
    )


async def test_results_are_compact_and_leave_out_internal_ids(monkeypatch):
    docs = [
        (_doc("x" * 2000, "lesson", "Quadratics"), 0.4),
        (_doc("Solve x^2 - 4 = 0", "question"), 0.1),
    ]
    monkeypatch.setattr(material, "_search", lambda topic: docs)
    out = json.loads(await material._search_study_material("quadratic equations"))
    assert [r["source"] for r in out["results"]] == ["past question", "lesson"]
    assert len(out["results"][1]["text"]) == material.EXCERPT
    assert "SECRET-ID" not in json.dumps(out)
    assert "Base the questions" in out["note"]


async def test_no_results_tells_the_model_to_use_its_own_knowledge(monkeypatch):
    monkeypatch.setattr(material, "_search", lambda topic: [])
    out = json.loads(await material._search_study_material("an obscure topic"))
    assert out["results"] == []
    assert "own knowledge" in out["note"]


async def test_a_search_outage_never_blocks_a_quiz(monkeypatch):
    def boom(topic):
        raise RuntimeError(
            "The action is unavailable under current cluster status STOPPED."
        )

    monkeypatch.setattr(material, "_search", boom)
    out = json.loads(await material._search_study_material("algebra"))
    assert out["results"] == []
    assert "unavailable" in out["note"].lower()


async def test_the_tool_runs_through_the_langchain_wrapper(monkeypatch):
    monkeypatch.setattr(material, "_search", lambda topic: [(_doc("Solve 2x=4"), 0.2)])
    material.register_material_tools()
    from app.ai.tutor.tools.registry import tool_spec

    spec = tool_spec("search_study_material")
    assert spec is not None and spec.mutating is False
    out = await spec.tool.ainvoke({"topic": "linear equations"})
    assert json.loads(out if isinstance(out, str) else out.content)["results"]


def test_practice_questions_route_to_the_quiz_when_a2ui_is_on(monkeypatch):
    monkeypatch.setattr(tutor_graph.settings, "ai_tutor_a2ui_enabled", True)
    for text in (
        "Give me one practice question on quadratic equations.",
        "Quiz me on algebra",
        "give me 3 practice questions on ratios",
    ):
        assert tutor_graph._heuristic_route(text) == "action", text
    assert tutor_graph._heuristic_route("Explain quadratic equations") != "action"


def test_practice_questions_keep_their_old_route_when_a2ui_is_off(monkeypatch):
    monkeypatch.setattr(tutor_graph.settings, "ai_tutor_a2ui_enabled", False)
    assert tutor_graph._heuristic_route("Give me a practice question") is None


def test_the_prompt_tells_the_model_to_search_before_it_writes_the_quiz():
    assert "search_study_material" in ACTION_A2UI_ADDENDUM
    assert ACTION_A2UI_ADDENDUM.index(
        "search_study_material"
    ) < ACTION_A2UI_ADDENDUM.index("create_quiz")
