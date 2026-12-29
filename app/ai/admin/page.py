"""What an admin has open, for admin Astra."""

from __future__ import annotations

from app.ai.admin.context import AdminToolContext
from app.ai.core.page import PageContext, page_line, quoted
from app.database.repositories.identity import users_repository
from app.database.repositories.question import questions_repository

PAGES = {
    "home": "the dashboard",
    "students": "the student list",
    "questions": "the question bank",
    "lessons": "the lesson tree",
    "library": "the library",
    "curriculum": "the subjects and curriculum page",
    "terms": "the academic terms",
    "announcements": "the announcements",
    "audit": "the audit log",
    "billing": "the billing page",
    "calibration": "the calibration page",
    "centers": "the centers page",
    "team": "the admin team",
}


async def admin_page(ctx: AdminToolContext, context: PageContext | None) -> str:
    async def student(user_id: str) -> str:
        user = await users_repository.by_id(ctx.session, user_id)
        if user is None or user.role != "STUDENT":
            return ""
        name = quoted(f"{user.first_name or ''} {user.last_name or ''}")
        return f"the student {name} (userId {user.id})"

    async def question(question_id: str) -> str:
        row = await questions_repository.by_id(ctx.session, question_id)
        if row is None:
            return ""
        return f"the question {quoted(row.question_text)} (questionId {row.id})"

    return await page_line(
        context,
        pages=PAGES,
        records={"student": student, "question": question},
        session=ctx.session,
    )
