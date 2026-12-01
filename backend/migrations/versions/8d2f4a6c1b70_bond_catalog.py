"""bond_catalog: справочник всех облигаций брокерского каталога
(поиск/фильтры: рейтинги, замещающие, субординированные)

Revision ID: 8d2f4a6c1b70
Revises: 5c91b03d953d
Create Date: 2026-11-28
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8d2f4a6c1b70"
down_revision: str | None = "5c91b03d953d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from app.core import money as _money
    op.create_table(
        "bond_catalog",
        sa.Column("figi", sa.String(length=32), nullable=False),
        sa.Column("isin", sa.String(length=16), nullable=True),
        sa.Column("ticker", sa.String(length=32), nullable=True),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column("class_code", sa.String(length=32), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("lot", sa.Integer(), nullable=False),
        sa.Column("nominal", _money.Money(), nullable=True),
        sa.Column("maturity", sa.Date(), nullable=True),
        sa.Column("coupon_per_year", sa.Integer(), nullable=True),
        sa.Column("floating", sa.Boolean(), nullable=False),
        sa.Column("perpetual", sa.Boolean(), nullable=False),
        sa.Column("subordinated", sa.Boolean(), nullable=False),
        sa.Column("replaced", sa.Boolean(), nullable=False),
        sa.Column("qual_only", sa.Boolean(), nullable=False),
        sa.Column("liquidity", sa.Boolean(), nullable=False),
        sa.Column("tradable", sa.Boolean(), nullable=False),
        sa.Column("rating_level", sa.String(length=8), nullable=True),
        sa.Column("rating_rank", sa.Integer(), nullable=True),
        sa.Column("rating_agency", sa.String(length=32), nullable=True),
        sa.Column("rating_date", sa.Date(), nullable=True),
        sa.Column("issue_size", sa.BigInteger(), nullable=True),
        sa.Column("country_risk", sa.String(length=64), nullable=True),
        sa.Column("sector", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("figi"),
    )
    op.create_index("ix_bond_catalog_isin", "bond_catalog", ["isin"])
    op.create_index("ix_bond_catalog_ticker", "bond_catalog", ["ticker"])
    op.create_index("ix_bond_catalog_class_code", "bond_catalog", ["class_code"])
    op.create_index("ix_bond_catalog_maturity", "bond_catalog", ["maturity"])
    op.create_index("ix_bond_catalog_rating_level", "bond_catalog", ["rating_level"])
    op.create_index("ix_bond_catalog_rating_rank", "bond_catalog", ["rating_rank"])


def downgrade() -> None:
    op.drop_table("bond_catalog")
