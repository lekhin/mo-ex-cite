"""Money arithmetic: everything is integer nano-currency (10^-9) in DB,
Decimal in code. Float never touches money."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import sqlalchemy as sa
from sqlalchemy.types import TypeDecorator

NANO = Decimal("0.000000001")
ZERO = Decimal(0)


def q9(v: Decimal) -> Decimal:
    """Quantize to nano precision (9 digits)."""
    return v.quantize(NANO, rounding=ROUND_HALF_UP)


def to_nano(v: Decimal | int | str) -> int:
    """Decimal amount -> integer nano units."""
    return int(q9(Decimal(v)) / NANO)


def from_nano(v: int | None) -> Decimal:
    """Integer nano units -> Decimal amount."""
    return Decimal(v or 0) * NANO


def quotation_dec(units: int, nano: int) -> Decimal:
    """T-Invest Quotation {units, nano} -> Decimal. Mapping is 1:1 with nano."""
    return Decimal(units) * NANO * Decimal(1_000_000_000) + Decimal(nano) * NANO


def dec_quotation(v: Decimal) -> tuple[int, int]:
    """Decimal -> (units, nano) for T-Invest requests."""
    total = int(q9(v) / NANO)
    return total // 1_000_000_000, total % 1_000_000_000


class Money(TypeDecorator):
    """Decimal stored as INTEGER nano in SQLite/Postgres."""

    impl = sa.BigInteger
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return to_nano(Decimal(value))

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return from_nano(value)


class Qty(TypeDecorator):
    """Fractional quantity (e.g. shares), stored scaled x10^6 to keep integers."""

    impl = sa.BigInteger
    cache_ok = True
    SCALE = Decimal(1_000_000)

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return int((Decimal(value) * self.SCALE).to_integral_value(rounding=ROUND_HALF_UP))

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return Decimal(value) / self.SCALE
