"""bond aci: НКД от брокера (GetAccruedInterests) в bond_params

Revision ID: 5c91b03d953d
Revises: 7c3e8a19b4d2
Create Date: 2026-11-28
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.money import Money

revision: str = "5c91b03d953d"
down_revision: str | None = "7c3e8a19b4d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("bond_params", sa.Column("aci_value", Money(), nullable=True))
    op.add_column("bond_params", sa.Column("aci_date", sa.Date(), nullable=True))
    op.add_column("bond_params", sa.Column("face_currency", sa.String(8), nullable=True))


def downgrade() -> None:
    op.drop_column("bond_params", "face_currency")
    op.drop_column("bond_params", "aci_date")
    op.drop_column("bond_params", "aci_value")
