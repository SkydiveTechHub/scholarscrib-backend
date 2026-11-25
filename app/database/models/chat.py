"""Chat threads, messages, RAG index jobs, and tutor feedback."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.db import Base
from app.database.models.columns import id_column, timestamp_column


class ChatThread(Base):
    __tablename__ = "ChatThread"
    __table_args__ = (
        Index("ChatThread_userId_updatedAt_idx", "userId", "updatedAt"),
        Index("ChatThread_userId_questionId_idx", "userId", "questionId"),
    )

    id: Mapped[str] = id_column()
    user_id: Mapped[str] = mapped_column(
        "userId", ForeignKey("User.id", ondelete="CASCADE")
    )
    title: Mapped[str | None] = mapped_column(String)
    subject_id: Mapped[str | None] = mapped_column(
        "subjectId", ForeignKey("Subject.id", ondelete="SET NULL")
    )
    topic_id: Mapped[str | None] = mapped_column(
        "topicId", ForeignKey("Topic.id", ondelete="SET NULL")
    )
    question_id: Mapped[str | None] = mapped_column(
        "questionId", ForeignKey("Question.id", ondelete="SET NULL")
    )
    lesson_id: Mapped[str | None] = mapped_column(
        "lessonId", ForeignKey("Lesson.id", ondelete="SET NULL")
    )
    # Denormalised snapshot from Question at thread-creation time so thread lists
    # can be grouped by exam context without joining back to Question.
    exam_type: Mapped[str | None] = mapped_column("examType", String, nullable=True)
    exam_year: Mapped[int | None] = mapped_column("examYear", Integer, nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    active_run: Mapped[dict | None] = mapped_column(
        "activeRun", JSONB, nullable=True, default=None
    )
    run_events: Mapped[list | None] = mapped_column(
        "runEvents", JSONB, nullable=True, default=None
    )
    created_at: Mapped[datetime] = timestamp_column("createdAt")
    updated_at: Mapped[datetime] = timestamp_column("updatedAt", onupdate=True)


class ChatMessage(Base):
    __tablename__ = "ChatMessage"
    __table_args__ = (
        Index("ChatMessage_threadId_createdAt_idx", "threadId", "createdAt"),
    )

    id: Mapped[str] = id_column()
    thread_id: Mapped[str] = mapped_column(
        "threadId", ForeignKey("ChatThread.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String)  # user | assistant | system
    content: Mapped[str] = mapped_column(Text)
    grounded_on: Mapped[list | None] = mapped_column("groundedOn", JSONB)
    # Deprecated. Cards saved before A2UI, as {id, component, props}. Read-only:
    # they are converted to ``a2ui`` when a message is read (genui/legacy.py).
    # The column stays so old chats keep their cards; drop it in a later
    # migration once those chats no longer matter.
    ui: Mapped[list | None] = mapped_column("ui", JSONB, nullable=True, default=None)
    tools: Mapped[list | None] = mapped_column(
        "tools", JSONB, nullable=True, default=None
    )
    # A2UI protocol messages (createSurface, updateComponents, ...) in order.
    a2ui: Mapped[list | None] = mapped_column(
        "a2ui", JSONB, nullable=True, default=None
    )
    created_at: Mapped[datetime] = timestamp_column("createdAt")


class TutorQuiz(Base):
    """A quiz Astra set in a chat. The answer key never leaves the server."""

    __tablename__ = "TutorQuiz"
    __table_args__ = (Index("TutorQuiz_threadId_idx", "threadId"),)

    id: Mapped[str] = id_column()
    thread_id: Mapped[str] = mapped_column(
        "threadId", ForeignKey("ChatThread.id", ondelete="CASCADE")
    )
    user_id: Mapped[str] = mapped_column(
        "userId", ForeignKey("User.id", ondelete="CASCADE")
    )
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    # [{"prompt", "choices", "answerIndex", "explanation"}]
    questions: Mapped[list] = mapped_column("questions", JSONB)
    # {"0": {"choice": 1, "correct": true}}; one entry per answered question.
    answers: Mapped[dict] = mapped_column(
        "answers", JSONB, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = timestamp_column("createdAt")


class RagIndexJob(Base):
    __tablename__ = "RagIndexJob"
    __table_args__ = (
        Index("RagIndexJob_status_createdAt_idx", "status", "createdAt"),
        Index("RagIndexJob_source_entityId_idx", "source", "entityId"),
    )

    id: Mapped[str] = id_column()
    source: Mapped[str] = mapped_column(String)  # lesson | question | material | full
    entity_id: Mapped[str | None] = mapped_column("entityId", String)
    status: Mapped[str] = mapped_column(String, default="PENDING")
    chunks: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = timestamp_column("createdAt")
    finished_at: Mapped[datetime | None] = mapped_column(
        "finishedAt", DateTime(timezone=True), nullable=True
    )


class ChatFeedback(Base):
    __tablename__ = "ChatFeedback"
    __table_args__ = (Index("ChatFeedback_messageId_idx", "messageId"),)

    id: Mapped[str] = id_column()
    message_id: Mapped[str] = mapped_column(
        "messageId", ForeignKey("ChatMessage.id", ondelete="CASCADE")
    )
    user_id: Mapped[str] = mapped_column(
        "userId", ForeignKey("User.id", ondelete="CASCADE")
    )
    rating: Mapped[str] = mapped_column(String)  # up | down
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = timestamp_column("createdAt")
