"""Grade quiz answers on the server. The key is read here and nowhere else."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.database.models.chat import TutorQuiz
from app.database.repositories.chat import tutor_quizzes_repository


async def _owned_quiz(
    session: AsyncSession, user_id: str, thread_id: str, quiz_id: str
) -> TutorQuiz:
    quiz = await tutor_quizzes_repository.by_id(session, quiz_id)
    if quiz is None or quiz.user_id != user_id or quiz.thread_id != thread_id:
        raise ApiError(404, "Quiz not found")
    return quiz


def _result(quiz: TutorQuiz, index: int, entry: dict) -> dict:
    question = quiz.questions[index]
    return {
        "questionIndex": index,
        "choiceIndex": entry["choice"],
        "correct": bool(entry["correct"]),
        "correctIndex": question["answerIndex"],
        "explanation": question.get("explanation") or "",
    }


def _state(quiz: TutorQuiz) -> dict:
    results = [
        _result(quiz, int(index), entry)
        for index, entry in sorted(quiz.answers.items(), key=lambda kv: int(kv[0]))
    ]
    return {
        "quizId": quiz.id,
        "total": len(quiz.questions),
        "answered": len(results),
        "score": sum(1 for item in results if item["correct"]),
        "results": results,
    }


async def get_quiz_state(
    session: AsyncSession, user_id: str, thread_id: str, quiz_id: str
) -> dict:
    """What the student has answered so far. Unanswered keys stay hidden."""
    quiz = await _owned_quiz(session, user_id, thread_id, quiz_id)
    return _state(quiz)


async def grade_quiz_answer(
    session: AsyncSession,
    user_id: str,
    thread_id: str,
    quiz_id: str,
    question_index: int,
    choice_index: int,
) -> dict:
    """Grade one answer. A question can be answered once; a repeat returns the
    first result, so the key cannot be found by trying every choice."""
    quiz = await _owned_quiz(session, user_id, thread_id, quiz_id)
    if not 0 <= question_index < len(quiz.questions):
        raise ApiError(422, "No such question")
    question = quiz.questions[question_index]
    if not 0 <= choice_index < len(question["choices"]):
        raise ApiError(422, "No such choice")
    key = str(question_index)
    if key not in quiz.answers:
        quiz.answers = {
            **quiz.answers,
            key: {
                "choice": choice_index,
                "correct": choice_index == question["answerIndex"],
            },
        }
        await session.commit()
    state = _state(quiz)
    state["result"] = _result(quiz, question_index, quiz.answers[key])
    return state
