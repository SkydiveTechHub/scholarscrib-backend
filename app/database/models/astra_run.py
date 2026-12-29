"""One row per Astra run: speed, cost and outcome. Never message text."""

from datetime import datetime

from sqlalchemy import Boolean, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.db import Base
from app.database.models.columns import id_column, timestamp_column


class AstraRun(Base):
    __tablename__ = "AstraRun"
    __table_args__ = (
        Index("AstraRun_surface_createdAt_idx", "surface", "createdAt"),
        Index("AstraRun_threadId_idx", "threadId"),
    )

    id: Mapped[str] = id_column()
    surface: Mapped[str] = mapped_column(String)  # tutor | admin | center
    kind: Mapped[str] = mapped_column(String)  # message | resume
    # Threads live in three tables, so this is a plain id with no foreign key.
    thread_id: Mapped[str | None] = mapped_column("threadId", String)
    # completed | paused | stopped | blocked | failed | aborted
    status: Mapped[str] = mapped_column(String)
    error_code: Mapped[str | None] = mapped_column("errorCode", String)
    models: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    input_tokens: Mapped[int] = mapped_column(
        "inputTokens", Integer, server_default=text("0")
    )
    output_tokens: Mapped[int] = mapped_column(
        "outputTokens", Integer, server_default=text("0")
    )
    # The part of the input tokens the provider read from its cache.
    cached_tokens: Mapped[int] = mapped_column(
        "cachedTokens", Integer, server_default=text("0")
    )
    first_token_ms: Mapped[int | None] = mapped_column("firstTokenMs", Integer)
    duration_ms: Mapped[int] = mapped_column("durationMs", Integer)
    prompt_hash: Mapped[str | None] = mapped_column("promptHash", String)
    # [{"name", "status", "ms"}], with no inputs or outputs.
    tool_calls: Mapped[list] = mapped_column(
        "toolCalls", JSONB, server_default=text("'[]'::jsonb")
    )
    unverified: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = timestamp_column("createdAt")
