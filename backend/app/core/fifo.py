"""FIFO engine: pure functions, no DB, fully unit-testable.

Conventions:
* buy:  payment = -(qty * price), commission column = fee (the real T-API
  cursor API sends payment without fee; a parallel broker_fee operation
  carries the fee cash separately)
* sell: payment = +(qty * price), commission column = fee
* legacy/demo rows may bake the fee into payment — then commission is 0.
* dividend/coupon/amortization: positive cash flow
* deposit/withdraw: +/- cash flow, no instrument
* fee operations: cash only (their parent's commission column already
  accounts for the fee in the lot basis — counting both is fine because
  the fee op feeds cash, the column feeds basis; they never mix)

Lot unit_cost = (-payment + commission) / qty; realized P&L =
(payment - commission) - matched cost.
"""
from __future__ import annotations

import datetime as dt
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal

ZERO = Decimal(0)


@dataclass
class Op:
    """Normalized operation input for the engine."""
    id: int
    account_id: int
    instrument_id: int
    kind: str                      # buy|sell|...
    traded_at: dt.datetime
    qty: Decimal                   # positive for buy/sell (absolute)
    payment: Decimal               # signed cash flow, RUB
    commission: Decimal = ZERO
    base_kind: str = "market"      # tax base of the instrument


@dataclass
class Lot:
    account_id: int
    instrument_id: int
    buy_op_id: int
    opened_at: dt.datetime
    qty_open: Decimal
    qty_left: Decimal
    unit_cost: Decimal
    ldv_date: dt.date

    @staticmethod
    def ldv_for(opened_at: dt.datetime, ldv_years: int = 3) -> dt.date:
        y = opened_at.year + ldv_years
        try:
            return opened_at.date().replace(year=y)
        except ValueError:  # Feb 29
            return opened_at.date().replace(year=y, day=28)


@dataclass
class Match:
    sell_op_id: int
    lot_id: int | None             # None = unmatched (history gap)
    qty: Decimal
    proceeds: Decimal              # RUB received for this slice
    cost: Decimal                  # RUB cost of this slice
    held_days: int
    year: int
    base_kind: str
    account_id: int = 1

    @property
    def pnl(self) -> Decimal:
        return self.proceeds - self.cost


@dataclass
class FifoResult:
    lots: list[Lot] = field(default_factory=list)
    matches: list[Match] = field(default_factory=list)

    def open_qty(self, account_id: int, instrument_id: int) -> Decimal:
        return sum(
            (l.qty_left for l in self.lots
             if l.account_id == account_id and l.instrument_id == instrument_id),
            ZERO,
        )


def build_fifo(ops: list[Op], ldv_years: int = 3) -> FifoResult:
    """Build tax lots and FIFO matches from a full operation history.

    Only `buy`/`sell` participate in lotting; other kinds are ignored here
    (they feed cash/dividend accounting elsewhere).
    """
    result = FifoResult()
    queues: dict[tuple[int, int], deque[Lot]] = {}

    for op in sorted(ops, key=lambda o: (o.traded_at, o.id)):
        if op.kind not in ("buy", "sell"):
            continue
        key = (op.account_id, op.instrument_id)
        dq = queues.setdefault(key, deque())

        if op.kind == "buy":
            if op.qty <= 0:
                continue
            cost = -op.payment + op.commission  # fee allocated into basis
            unit_cost = (cost / op.qty)
            lot = Lot(
                account_id=op.account_id,
                instrument_id=op.instrument_id,
                buy_op_id=op.id,
                opened_at=op.traded_at,
                qty_open=op.qty,
                qty_left=op.qty,
                unit_cost=unit_cost,
                ldv_date=Lot.ldv_for(op.traded_at, ldv_years),
            )
            dq.append(lot)
            result.lots.append(lot)

        else:  # sell
            remaining = op.qty
            if remaining <= 0:
                continue
            # proceeds distributed proportionally to sold qty, fee netted out
            total_proceeds = op.payment - op.commission
            total_qty = op.qty
            while remaining > 0:
                while dq and dq[0].qty_left <= 0:
                    dq.popleft()
                if not dq:
                    break
                lot = dq[0]
                take = min(remaining, lot.qty_left)
                share = total_proceeds * take / total_qty
                cost = lot.unit_cost * take
                lot.qty_left -= take
                remaining -= take
                result.matches.append(Match(
                    sell_op_id=op.id,
                    lot_id=id(lot),
                    qty=take,
                    proceeds=share,
                    cost=cost,
                    held_days=(op.traded_at.date() - lot.opened_at.date()).days,
                    year=op.traded_at.year,
                    base_kind=op.base_kind,
                    account_id=op.account_id,
                ))
            if remaining > 0:
                # gap in history (sold more than we have buys for):
                # record an unmatched match with zero cost so P&L stays honest-ish.
                share = total_proceeds * remaining / total_qty
                result.matches.append(Match(
                    sell_op_id=op.id, lot_id=None, qty=remaining,
                    proceeds=share, cost=ZERO, held_days=0,
                    year=op.traded_at.year, base_kind=op.base_kind,
                    account_id=op.account_id,
                ))
    # stabilize lot_id by index in result.lots (id(obj) is fine in-memory too)
    lot_ids = {id(l): i + 1 for i, l in enumerate(result.lots)}
    for m in result.matches:
        if m.lot_id is not None:
            m.lot_id = lot_ids.get(m.lot_id, m.lot_id)
    return result


def positions_from_ops(ops: list[Op]) -> tuple[dict[tuple[int, int], Decimal], dict[int, Decimal]]:
    """(qty per (account, instrument), cash per account) from raw ops."""
    qty: dict[tuple[int, int], Decimal] = {}
    cash: dict[int, Decimal] = {}
    for op in ops:
        cash[op.account_id] = cash.get(op.account_id, ZERO) + op.payment
        if op.instrument_id and op.kind in ("buy", "sell"):
            sign = Decimal(1) if op.kind == "buy" else Decimal(-1)
            k = (op.account_id, op.instrument_id)
            qty[k] = qty.get(k, ZERO) + sign * op.qty
    return qty, cash
