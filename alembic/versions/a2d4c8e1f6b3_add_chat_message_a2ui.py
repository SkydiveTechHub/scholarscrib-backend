"""Add ChatMessage.a2ui for A2UI surfaces

Revision ID: a2d4c8e1f6b3
Revises: f6c2a9d1e710
Create Date: 2026-11-25 12:00:00.000000

"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "a2d4c8e1f6b3"
down_revision = "f6c2a9d1e710"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ChatMessage",
        sa.Column("a2ui", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("ChatMessage", "a2ui")
