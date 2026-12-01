"""index_exclusions: тикеры, исключаемые оптимизатором из докупок

Revision ID: 7c3e8a19b4d2
Revises: 4b1c9d2f7a10
Create Date: 2026-11-28
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7c3e8a19b4d2"
down_revision: str | None = "4b1c9d2f7a10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "index_exclusions",
        sa.Column("ticker", sa.String(length=32), nullable=False),
        sa.Column("note", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("ticker"),
    )


def downgrade() -> None:
    op.drop_table("index_exclusions")
