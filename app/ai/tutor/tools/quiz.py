"""The ``create_quiz`` tool. Astra writes the questions and the answer key;
only the questions reach the student, and answers are graded on the server."""

from __future__ import annotations

import json
import random
import re

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from app.ai.tutor.tools.context import get_tool_context
from app.ai.tutor.tools.registry import ToolSpec, register_tool
from app.core.errors import ApiError
from app.database.models.chat import TutorQuiz
from app.database.repositories.chat import tutor_quizzes_repository

_TAG_RE = re.compile(r"<[^>]*>")
MAX_QUESTIONS = 5


class QuizQuestionArgs(BaseModel):
    prompt: str = Field(min_length=1, max_length=1000)
    choices: list[str] = Field(min_length=2, max_length=4)
    answerIndex: int = Field(
        ge=0, description="Zero-based index of the correct choice. Kept secret."
    )
    explanation: str = Field(
        default="",
        max_length=600,
        description="Why that choice is right. Shown only after the student answers.",
    )


class CreateQuizArgs(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    questions: list[QuizQuestionArgs] = Field(min_length=1, max_length=MAX_QUESTIONS)


# Options whose meaning depends on their place ("A and B", "all of the above").
_ORDERED = re.compile(
    r"\b(all|none|both|neither)\b.*\b(above|these|them)\b|\b[a-d]\s*(and|&)\s*[a-d]\b",
    re.I,
)


def shuffled(choices: list[str], answer_index: int) -> tuple[list[str], int]:
    """Spread the right answer over every position.

    Models tend to put it first, which makes a quiz guessable. Options that only
    make sense in order ("all of the above") are left alone.
    """
    if any(_ORDERED.search(choice) for choice in choices):
        return choices, answer_index
    order = list(range(len(choices)))
    random.shuffle(order)
    return [choices[i] for i in order], order.index(answer_index)


def _clean(text: str, limit: int) -> str:
    return _TAG_RE.sub("", text).replace("<", "").replace(">", "").strip()[:limit]


async def _create_quiz(questions: list[dict], title: str | None = None) -> str:
    ctx = get_tool_context()
    if not ctx.thread_id:
        raise ApiError(500, "No chat thread for this quiz")
    stored: list[dict] = []
    for raw in questions:
        item = QuizQuestionArgs.model_validate(raw)
        choices = [_clean(choice, 300) for choice in item.choices]
        if item.answerIndex >= len(choices) or not all(choices):
            return json.dumps({"error": "answerIndex must point at a non-empty choice"})
        prompt = _clean(item.prompt, 1000)
        if not prompt:
            return json.dumps({"error": "every question needs a prompt"})
        choices, answer_index = shuffled(choices, item.answerIndex)
        stored.append(
            {
                "prompt": prompt,
                "choices": choices,
                "answerIndex": answer_index,
                "explanation": _clean(item.explanation, 600),
            }
        )
    quiz = TutorQuiz(
        thread_id=ctx.thread_id,
        user_id=ctx.user_id,
        title=_clean(title, 120) if title else None,
        questions=stored,
        answers={},
    )
    await tutor_quizzes_repository.add(ctx.session, quiz, flush=True)
    # The model sees the questions it wrote, never a way to reveal the key.
    return json.dumps(
        {
            "quizId": quiz.id,
            "title": quiz.title,
            "questions": [
                {"prompt": q["prompt"], "choices": q["choices"]} for q in stored
            ],
            "note": (
                "The quiz card is now on screen and grades itself. Do not "
                "repeat the questions or reveal any answer."
            ),
        }
    )


def register_quiz_tools() -> None:
    tool = StructuredTool.from_function(
        coroutine=_create_quiz,
        name="create_quiz",
        description=(
            "Show the student a short multiple-choice quiz (1 to 5 questions, "
            "2 to 4 choices each) when they ask to be quizzed or tested. Put "
            "the correct choice's zero-based index in answerIndex and a short "
            "explanation; both stay private until the student answers."
        ),
        args_schema=CreateQuizArgs,
    )
    register_tool(
        ToolSpec(
            name="create_quiz",
            mutating=False,
            feature=None,
            tool=tool,
            summary_fn=lambda _: "",
        )
    )
