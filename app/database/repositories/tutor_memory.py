"""Repository for what Astra remembers about a student."""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import TutorMemory
from app.database.repositories.base import BaseRepository


class TutorMemoriesRepository(BaseRepository[TutorMemory]):
    model = TutorMemory

    async def live(
        self, session: AsyncSession, user_id: str, now: datetime
    ) -> list[TutorMemory]:
        """The student's memories that have not expired, newest first."""
        return await self.list_where(
            session,
            TutorMemory.user_id == user_id,
            TutorMemory.expires_at > now,
            order_by=(TutorMemory.updated_at.desc(), TutorMemory.id),
        )

    async def mine(
        self, session: AsyncSession, user_id: str, memory_id: str, now: datetime
    ) -> TutorMemory | None:
        return await self.first(
            session,
            TutorMemory.id == memory_id,
            TutorMemory.user_id == user_id,
            TutorMemory.expires_at > now,
        )


tutor_memories_repository = TutorMemoriesRepository()
