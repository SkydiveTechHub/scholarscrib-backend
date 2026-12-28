"""Add TutorQuiz for in-chat quizzes graded on the server

Revision ID: b7c3d9e2a4f1
Revises: a2d4c8e1f6b3
Create Date: 2026-11-25 14:00:00.000000

"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "b7c3d9e2a4f1"
down_revision = "a2d4c8e1f6b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "TutorQuiz",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("threadId", sa.String(), nullable=False),
        sa.Column("userId", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column("questions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "answers",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "createdAt",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["threadId"], ["ChatThread.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["userId"], ["User.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("TutorQuiz_threadId_idx", "TutorQuiz", ["threadId"])


def downgrade() -> None:
    op.drop_index("TutorQuiz_threadId_idx", table_name="TutorQuiz")
    op.drop_table("TutorQuiz")
