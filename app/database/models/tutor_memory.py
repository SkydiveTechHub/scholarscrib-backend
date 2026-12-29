"""What a student agreed Astra may remember about them."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.db import Base
from app.database.models.columns import id_column, timestamp_column


class TutorMemory(Base):
    __tablename__ = "TutorMemory"
    __table_args__ = (Index("TutorMemory_userId_expiresAt_idx", "userId", "expiresAt"),)

    id: Mapped[str] = id_column()
    user_id: Mapped[str] = mapped_column(
        "userId", ForeignKey("User.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String)  # preference | goal | fact
    text: Mapped[str] = mapped_column(String(300))
    expires_at: Mapped[datetime] = mapped_column("expiresAt", DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(
        "lastUsedAt", DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = timestamp_column("createdAt")
    updated_at: Mapped[datetime] = timestamp_column("updatedAt", onupdate=True)
