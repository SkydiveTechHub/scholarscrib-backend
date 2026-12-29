"""What a student has open, for the student tutor."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.ai.core.page import PageContext, page_line, quoted
from app.ai.tutor.tools.context import TutorToolContext
from app.database.models import Lesson, Subject, Subtopic, Topic
from app.database.models.chat import ChatThread
from app.database.repositories.question import questions_repository

PAGES = {
    "dashboard": "their dashboard",
    "classroom": "the classroom",
    "practice": "the practice page",
    "flashcards": "their flashcards",
    "library": "the library",
    "performance": "their performance page",
    "study-plan": "their study plan",
    "achievements": "their achievements",
    "assigned": "work their center assigned",
    "recommendations": "recommendations from their center",
}


async def tutor_page(
    ctx: TutorToolContext, thread: ChatThread, context: PageContext | None
) -> tuple[str, dict[str, Any]]:
    """The note line, and the part of the state that says where to search.

    A chat keeps the lesson it started from. When another lesson is open now, a
    search held to the first would miss what the student is looking at, so it
    widens to the subject they share, or to everything.
    """
    scope: dict[str, Any] = {}

    async def lesson(lesson_id: str) -> str:
        row = (
            await ctx.session.execute(
                select(Lesson.title, Topic.title, Subject.id, Subject.name)
                .join(Subtopic, Subtopic.id == Lesson.subtopic_id)
                .join(Topic, Topic.id == Subtopic.topic_id)
                .join(Subject, Subject.id == Topic.subject_id)
                .where(Lesson.id == lesson_id)
            )
        ).one_or_none()
        if row is None:
            return ""
        title, topic, subject_id, subject = row
        if thread.lesson_id and thread.lesson_id != lesson_id:
            same = thread.subject_id == subject_id
            scope.update(
                lesson_id=None, topic_id=None, subject_id=subject_id if same else None
            )
        return f"the lesson {quoted(title)} in {quoted(topic)}, {quoted(subject)}"

    async def question(question_id: str) -> str:
        row = await questions_repository.by_id(ctx.session, question_id)
        return f"the question {quoted(row.question_text, 400)}" if row else ""

    line = await page_line(
        context,
        pages=PAGES,
        records={"lesson": lesson, "question": question},
        session=ctx.session,
    )
    return line, scope
