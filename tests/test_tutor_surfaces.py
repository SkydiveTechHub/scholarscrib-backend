"""Cards built from tool data, the server-graded quiz, and approval cards."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.ai.core.genui import A2uiTurn
from app.ai.tutor import quiz as quiz_service
from app.ai.tutor.surfaces import proposal_surface, surface_for_tool
from app.ai.tutor.tools import quiz as quiz_tool
from app.ai.tutor.tools.context import (
    TutorToolContext,
    reset_tool_context,
    set_tool_context,
)
from app.core.errors import ApiError
from app.database.models.chat import TutorQuiz


def _components(messages: list[dict]) -> dict[str, dict]:
    assert len(messages) == 1
    return {c["id"]: c for c in messages[0]["createSurface"]["components"]}


def test_performance_card_uses_the_tool_numbers_and_clamps_them():
    data = {
        "attemptTotal": 40,
        "subjects": [
            {"name": "Maths", "mastery": 62},
            {"name": "English", "mastery": 130},
            {"name": "Broken", "mastery": "n/a"},
            {"name": "", "mastery": 50},
        ],
    }
    parts = _components(surface_for_tool("get_performance_summary", json.dumps(data)))
    assert parts["attempts"]["value"] == "40"
    assert parts["mastery"]["items"] == [
        {"label": "Maths", "percent": 62.0},
        {"label": "English", "percent": 100.0},
    ]
    assert parts["root"]["children"] == ["attempts", "mastery"]


def test_dashboard_card_shows_accuracy_streak_and_today():
    data = {
        "accuracy": 74,
        "streak": 1,
        "todayItems": [
            {
                "date": "2026-11-25",
                "topicTitle": "Quadratics",
                "activityType": "PRACTICE",
                "durationMinutes": 30,
                "status": "TODO",
            }
        ],
    }
    parts = _components(surface_for_tool("get_dashboard_summary", json.dumps(data)))
    assert parts["accuracy"]["value"] == "74%"
    assert parts["streak"]["value"] == "1 day"
    assert parts["sessions"]["items"][0]["detail"] == "PRACTICE · 30 min"


def test_standings_and_plan_cards():
    standings = {
        "topics": [{"title": "Algebra", "subjectName": "Maths", "mastery": 82}]
    }
    parts = _components(surface_for_tool("get_topic_standings", json.dumps(standings)))
    assert parts["topics"]["items"][0]["label"] == "Algebra (Maths)"
    plan = {"plan": {"upcomingItems": [{"date": "2026-11-26", "topicTitle": "Ratios"}]}}
    parts = _components(surface_for_tool("get_study_plan", json.dumps(plan)))
    assert parts["sessions"]["items"][0]["title"] == "Ratios"
    assert surface_for_tool("get_study_plan", json.dumps({"plan": None})) == []


@pytest.mark.parametrize(
    "name,output",
    [
        ("get_performance_summary", '{"error": "boom"}'),
        ("get_performance_summary", "not json"),
        ("get_performance_summary", '{"subjects": []}'),
        ("get_topic_standings", '{"topics": []}'),
        ("list_subjects", "{}"),
        ("made_up_tool", "{}"),
    ],
)
def test_nothing_to_draw_means_no_card(name, output):
    assert surface_for_tool(name, output) == []


def test_tool_message_objects_are_read_through_content():
    message = SimpleNamespace(content=json.dumps({"attemptTotal": 3, "subjects": []}))
    assert surface_for_tool("get_performance_summary", message)


def test_html_in_tool_text_is_stripped_from_the_card():
    data = {"topics": [{"title": "Algebra<script>x</script>", "mastery": 50}]}
    parts = _components(surface_for_tool("get_topic_standings", json.dumps(data)))
    assert "<" not in parts["topics"]["items"][0]["label"]


def test_the_model_cannot_write_server_only_components():
    for body in (
        'Quiz("q1", [{prompt: "2+2", choices: ["3", "4"]}])',
        'ActionProposal("a1", "Do it")',
    ):
        turn = A2uiTurn()
        shown, messages = turn.feed(
            f'Hi.\n<a2ui>\nsurface("ui")\nroot = Column([{body}])\n</a2ui>'
        )
        more, extra = turn.close()
        assert turn.rejected, body
        assert "Hi." in shown + more
        assert not any(
            "createSurface" in m and "Quiz" in json.dumps(m) for m in messages + extra
        )


def test_proposal_card_carries_only_what_the_student_sees():
    proposal = {
        "actionId": "act1",
        "summary": "Plan: Archive the plan <b>now</b>",
        "destructive": True,
        "args": {"secret": "x"},
        "checkpointId": "cp1",
    }
    parts = _components(proposal_surface(proposal))
    card = parts["proposal"]
    assert card["actionId"] == "act1" and card["destructive"] is True
    assert "<" not in card["summary"]
    assert "secret" not in json.dumps(parts) and "cp1" not in json.dumps(parts)
    assert proposal_surface({"actionId": "", "summary": "x"}) == []


# --- quiz tool and grading -------------------------------------------------

KEY = [
    {
        "prompt": "2 + 2?",
        "choices": ["3", "4", "5"],
        "answerIndex": 1,
        "explanation": "Add them.",
    },
    {
        "prompt": "Capital of Mali?",
        "choices": ["Bamako", "Dakar"],
        "answerIndex": 0,
        "explanation": "Bamako.",
    },
]


def _quiz(**kw) -> TutorQuiz:
    return TutorQuiz(
        id="q1",
        thread_id="t1",
        user_id="u1",
        title="Mini quiz",
        questions=kw.get("questions", KEY),
        answers=kw.get("answers", {}),
    )


class _Session:
    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1


@pytest.fixture
def stored(monkeypatch):
    holder = {"quiz": _quiz()}

    async def by_id(session, quiz_id):
        quiz = holder["quiz"]
        return quiz if quiz is not None and quiz_id == quiz.id else None

    monkeypatch.setattr(quiz_service.tutor_quizzes_repository, "by_id", by_id)
    return holder


async def test_grading_reveals_the_key_only_for_the_answered_question(stored):
    session = _Session()
    out = await quiz_service.grade_quiz_answer(session, "u1", "t1", "q1", 0, 2)
    assert out["result"] == {
        "questionIndex": 0,
        "choiceIndex": 2,
        "correct": False,
        "correctIndex": 1,
        "explanation": "Add them.",
    }
    assert out["answered"] == 1 and out["score"] == 0 and out["total"] == 2
    assert "Bamako" not in json.dumps(out)
    assert [r["questionIndex"] for r in out["results"]] == [0]
    assert session.commits == 1


async def test_a_question_can_only_be_answered_once(stored):
    session = _Session()
    await quiz_service.grade_quiz_answer(session, "u1", "t1", "q1", 0, 2)
    again = await quiz_service.grade_quiz_answer(session, "u1", "t1", "q1", 0, 1)
    assert again["result"]["choiceIndex"] == 2
    assert again["result"]["correct"] is False
    assert session.commits == 1
    assert again["score"] == 0


async def test_score_counts_correct_answers_and_state_survives_reload(stored):
    session = _Session()
    await quiz_service.grade_quiz_answer(session, "u1", "t1", "q1", 0, 1)
    done = await quiz_service.grade_quiz_answer(session, "u1", "t1", "q1", 1, 1)
    assert done["answered"] == 2 and done["score"] == 1
    state = await quiz_service.get_quiz_state(session, "u1", "t1", "q1")
    assert state["score"] == 1 and len(state["results"]) == 2


@pytest.mark.parametrize(
    "who,question,choice,status",
    [
        (("u2", "t1", "q1"), 0, 0, 404),
        (("u1", "t9", "q1"), 0, 0, 404),
        (("u1", "t1", "nope"), 0, 0, 404),
        (("u1", "t1", "q1"), 5, 0, 422),
        (("u1", "t1", "q1"), 0, 3, 422),
    ],
)
async def test_grading_rejects_strangers_and_bad_indexes(
    stored, who, question, choice, status
):
    with pytest.raises(ApiError) as caught:
        await quiz_service.grade_quiz_answer(_Session(), *who, question, choice)
    assert caught.value.status_code == status


class _Repo:
    def __init__(self):
        self.added: list[TutorQuiz] = []

    async def add(self, session, quiz, flush=False):
        quiz.id = "newquiz"
        self.added.append(quiz)


@pytest.fixture
def tool_ctx(monkeypatch):
    repo = _Repo()
    monkeypatch.setattr(quiz_tool, "tutor_quizzes_repository", repo)
    token = set_tool_context(
        TutorToolContext(
            session=_Session(),  # type: ignore[arg-type]
            user_id="u1",
            class_level=None,
            track=None,
            tier="PREMIUM",
            thread_id="t1",
        )
    )
    yield repo
    reset_tool_context(token)


async def test_quiz_tool_keeps_the_key_server_side(tool_ctx):
    out = await quiz_tool._create_quiz(KEY, "Mini <b>quiz</b>")
    data = json.loads(out)
    assert data["quizId"] == "newquiz" and data["title"] == "Mini quiz"
    assert "answerIndex" not in out and "explanation" not in out
    assert "Add them" not in out
    saved = tool_ctx.added[0]
    assert saved.thread_id == "t1" and saved.user_id == "u1"
    first = saved.questions[0]
    assert first["choices"][first["answerIndex"]] == "4"  # still the right answer
    card = _components(surface_for_tool("create_quiz", out))["quiz"]
    assert card["quizId"] == "newquiz"
    assert "answerIndex" not in json.dumps(card)


async def test_quiz_tool_rejects_an_answer_that_points_nowhere(tool_ctx):
    bad = [{**KEY[0], "answerIndex": 7}]
    out = await quiz_tool._create_quiz(bad)
    assert "error" in json.loads(out)
    assert tool_ctx.added == []


async def test_quiz_tool_runs_through_the_langchain_wrapper(tool_ctx):
    """ToolNode calls the tool with the validated args, not our raw dicts."""
    quiz_tool.register_quiz_tools()
    from app.ai.tutor.tools.registry import tool_spec

    spec = tool_spec("create_quiz")
    assert spec is not None and spec.mutating is False
    out = await spec.tool.ainvoke({"title": "T", "questions": KEY})
    data = json.loads(out if isinstance(out, str) else out.content)
    assert data["quizId"] == "newquiz" and len(data["questions"]) == 2
    second = tool_ctx.added[0].questions[1]
    assert second["choices"][second["answerIndex"]] == "Bamako"


# --- shared components and the collector -----------------------------------


def test_data_table_trims_pads_and_validates():
    from app.ai.core.genui.build import build_surface
    from app.ai.core.genui.components import data_table

    table = data_table(
        "t",
        ["Name", "Email", "Active"],
        [["Ada", "a@x.com", True], ["Bo"], ["Cy", None, False, "extra"]],
        title="Students",
        total=120,
    )
    assert table is not None
    assert table["rows"] == [
        ["Ada", "a@x.com", "Yes"],
        ["Bo", "-", "-"],
        ["Cy", "-", "No"],
    ]
    assert table["total"] == 120
    parts = _components(build_surface("data_students", [table]))
    assert parts["t"]["columns"] == ["Name", "Email", "Active"]
    assert data_table("t", ["A"], []) is None
    assert data_table("t", [], [["x"]]) is None


def test_data_table_caps_rows_and_ignores_a_total_smaller_than_the_page():
    from app.ai.core.genui.components import data_table

    table = data_table("t", ["A"], [[str(i)] for i in range(80)], total=10)
    assert table is not None
    assert len(table["rows"]) == 50
    assert "total" not in table


def test_bar_chart_drops_bad_values_and_validates():
    from app.ai.core.genui.build import build_surface
    from app.ai.core.genui.components import bar_chart

    chart = bar_chart(
        "b",
        [("Mon", 120, "120 tokens"), ("Tue", -1, None), ("Wed", 30, None)],
        title="Tokens",
    )
    assert chart is not None
    assert [item["label"] for item in chart["items"]] == ["Mon", "Wed"]
    assert chart["items"][0]["display"] == "120 tokens"
    assert _components(build_surface("data_tokens", [chart]))["b"]["title"] == "Tokens"
    assert bar_chart("b", [("x", -5, None)]) is None


def test_the_model_cannot_write_tables_or_charts():
    for body in (
        'DataTable(["A"], [["1"]])',
        'BarChart("t", [{label: "a", value: 1}])',
    ):
        turn = A2uiTurn()
        turn.feed(f'<a2ui>\nsurface("ui")\nroot = Column([{body}])\n</a2ui>')
        turn.close()
        assert turn.rejected, body


def test_collector_drops_a_surface_created_twice():
    from app.ai.core.genui.build import SurfaceCollector

    first = [{"version": "1.0", "createSurface": {"surfaceId": "a"}}]
    update = [{"version": "1.0", "updateComponents": {"surfaceId": "a"}}]
    collector = SurfaceCollector()
    assert collector.add(first) == first
    assert collector.add(first) == []
    assert collector.add(update) == update
    assert collector.messages == [*first, *update]


# --- the right answer must not always sit in the same place -----------------


def test_the_right_answer_lands_in_every_position_and_stays_the_key():
    from app.ai.tutor.tools.quiz import shuffled

    choices = ["right", "wrong 1", "wrong 2", "wrong 3"]
    seen = set()
    for _ in range(400):
        mixed, key = shuffled(choices, 0)
        assert sorted(mixed) == sorted(choices)
        assert mixed[key] == "right"  # the key still points at the same answer
        seen.add(key)
    assert seen == {0, 1, 2, 3}


def test_options_that_depend_on_order_are_not_shuffled():
    from app.ai.tutor.tools.quiz import shuffled

    for choices in (
        ["2", "3", "4", "All of the above"],
        ["x", "y", "Both A and B", "None of these"],
    ):
        assert shuffled(choices, 3) == (choices, 3)


async def test_a_stored_quiz_keeps_a_correct_key_after_shuffling(tool_ctx):
    questions = [
        {
            "prompt": f"Q{i}",
            "choices": ["right", "w1", "w2"],
            "answerIndex": 0,
            "explanation": "because",
        }
        for i in range(5)
    ]
    out = json.loads(await quiz_tool._create_quiz(questions))
    stored = tool_ctx.added[-1].questions
    for q in stored:
        assert q["choices"][q["answerIndex"]] == "right"
    # what the model and the card see matches what is stored, in the same order
    assert [q["choices"] for q in out["questions"]] == [q["choices"] for q in stored]


# --- the approval card updates in place after the decision -------------------


def _card(surface: list[dict]) -> dict:
    return _components(surface)["proposal"]


def _approval_surface() -> list[dict]:
    return proposal_surface(
        {
            "actionId": "act1",
            "summary": "Plan: Create a study plan",
            "destructive": False,
        }
    )


def _outcome(approved, result, tool):
    from app.ai.tutor.surfaces import proposal_outcome

    return proposal_outcome(
        _approval_surface(), approved=approved, result=result, tool=tool
    )


def _updated(messages: list[dict]) -> dict:
    assert len(messages) == 1
    (component,) = messages[0]["updateComponents"]["components"]
    assert messages[0]["updateComponents"]["surfaceId"] == "proposal"
    return component


def test_an_approved_plan_updates_the_card_in_place_with_a_link():
    done = _updated(
        _outcome(
            True,
            {
                "ok": True,
                "message": "Created your study plan.",
                "planId": "SECRET-PLAN-ID",
                "tool": "create_study_plan",
            },
            "create_study_plan",
        )
    )
    assert done["id"] == "proposal" and done["actionId"] == "act1"
    assert done["summary"] == "Plan: Create a study plan"  # the plan stays visible
    assert done["status"] == "applied"
    assert done["outcome"] == "Created your study plan."
    assert (done["linkLabel"], done["linkPath"]) == ("View study plan", "/study-plan")


def test_the_plan_id_never_reaches_the_card():
    messages = _outcome(
        True,
        {"ok": True, "message": "Created.", "planId": "SECRET-PLAN-ID"},
        "create_study_plan",
    )
    assert "SECRET-PLAN-ID" not in json.dumps(messages)


def test_a_dismissed_plan_says_nothing_changed_and_has_no_link():
    done = _updated(_outcome(False, None, "create_study_plan"))
    assert done["status"] == "dismissed"
    assert done["outcome"] == "No changes were made."
    assert "linkPath" not in done


def test_a_failed_change_shows_the_reason_and_no_link():
    done = _updated(
        _outcome(
            True,
            {"ok": False, "error": "That plan no longer exists."},
            "update_study_plan",
        )
    )
    assert done["status"] == "failed"
    assert done["outcome"] == "That plan no longer exists."
    assert "linkPath" not in done


def test_archiving_a_plan_has_no_link_to_a_plan_that_is_gone():
    done = _updated(
        _outcome(
            True, {"ok": True, "message": "Archived your plan."}, "delete_study_plan"
        )
    )
    assert done["status"] == "applied" and "linkPath" not in done


def test_a_missing_message_falls_back_to_friendly_default_text():
    done = _updated(_outcome(True, {"ok": True}, "create_study_plan"))
    assert done["outcome"] == "Your study plan is ready."


def test_html_in_an_outcome_is_stripped():
    done = _updated(
        _outcome(
            True,
            {"ok": True, "message": "Done <script>x</script>"},
            "create_study_plan",
        )
    )
    assert "<" not in done["outcome"]


def test_no_approval_card_means_no_update():
    from app.ai.tutor.surfaces import proposal_outcome

    other = [
        {"version": "1.0", "createSurface": {"surfaceId": "quiz_1", "components": []}}
    ]
    assert proposal_outcome(other, approved=True, result={"ok": True}, tool="x") == []
    assert proposal_outcome([], approved=True, result={"ok": True}, tool="x") == []


async def test_the_reply_text_no_longer_prints_a_plan_id():
    from app.ai.tutor.tools.agent import action_outcome_node

    out = await action_outcome_node(
        {
            "action_result": {
                "ok": True,
                "message": "Created your study plan.",
                "planId": "SECRET-PLAN-ID",
            }
        }
    )
    text = out["messages"][0].content
    assert "SECRET-PLAN-ID" not in text and "Plan id" not in text
    assert text == "Created your study plan."
