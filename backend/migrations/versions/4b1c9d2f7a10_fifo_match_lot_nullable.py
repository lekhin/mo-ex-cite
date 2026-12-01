"""fifo_matches.lot_id nullable

Unmatched sells (history gap: paper bought before tracking started /
transferred in) legitimately have no lot — record them with NULL lot_id.

Revision ID: 4b1c9d2f7a10
Revises: eaec555cf770
Create Date: 2026-11-28
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4b1c9d2f7a10"
down_revision: str | None = "eaec555cf770"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("fifo_matches") as batch_op:
        batch_op.alter_column("lot_id", existing_type=sa.Integer(),
                              nullable=True)


def downgrade() -> None:
    with op.batch_alter_table("fifo_matches") as batch_op:
        batch_op.alter_column("lot_id", existing_type=sa.Integer(),
                              nullable=False)
