"""Add a2ui surfaces to admin and center chat messages

Revision ID: c9a5e1d3b7f2
Revises: b7c3d9e2a4f1
Create Date: 2026-11-25 16:00:00.000000

"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "c9a5e1d3b7f2"
down_revision = "b7c3d9e2a4f1"
branch_labels = None
depends_on = None

_TABLES = ("AdminChatMessage", "CenterChatMessage")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column("a2ui", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "a2ui")
