"""What a center's staff member has open, for center Astra.

Only this center's assignments and active students, and only their names: the
results stay behind the assignment-scoped tools.
"""

from __future__ import annotations

from app.ai.center_astra.context import CenterAstraContext
from app.ai.core.page import PageContext, page_line, quoted
from app.database.repositories.centers import (
    assignments_repository,
    memberships_repository,
)
from app.database.repositories.identity import users_repository

PAGES = {
    "home": "the center dashboard",
    "roster": "the center roster",
    "assignments": "the assignment list",
    "students": "the student list",
    "team": "the center team",
    "settings": "the center settings",
    "billing": "the center billing page",
}


async def center_page(ctx: CenterAstraContext, context: PageContext | None) -> str:
    async def assignment(assignment_id: str) -> str:
        row = await assignments_repository.by_center(
            ctx.session, ctx.center_id, assignment_id
        )
        if row is None:
            return ""
        return f"the assignment {quoted(row.title)} (assignmentId {row.id})"

    async def student(student_id: str) -> str:
        member = await memberships_repository.by_center_user(
            ctx.session, ctx.center_id, student_id
        )
        if member is None or member.kind != "STUDENT" or member.status != "ACTIVE":
            return ""
        user = await users_repository.by_id(ctx.session, student_id)
        if user is None:
            return ""
        name = quoted(f"{user.first_name or ''} {user.last_name or ''}")
        return f"the student {name} (studentId {user.id})"

    return await page_line(
        context,
        pages=PAGES,
        records={"assignment": assignment, "student": student},
        session=ctx.session,
    )
