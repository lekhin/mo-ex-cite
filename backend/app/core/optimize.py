"""Portfolio optimization plans (the two questions the UI asks):

1. "Что докупить на сумму X, чтобы стать ближе к индексу"  -> `allocate_deposit`
   (implemented on top of `rebalance.plan_rebalance` in the service layer);
2. "Что продать, чтобы сальдировать убытки" (loss harvesting) -> `harvest_orders`.

FIFO matters for #2: a sell order always consumes the OLDEST lots of an
instrument, so one cannot pick "just the losing lot" — the plan must simulate
the FIFO prefix. If the oldest lot is a gain, selling later losing lots drags
that gain along, so only prefixes with a net loss (and a real tax saving) make
the list. ЛДВ (3-летняя льгота) is respected per lot: an already-vested gain
lot inside the prefix pays no НДФЛ, an unvested one is flagged as a risk.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from app.core.fifo import Lot

ZERO = Decimal(0)


@dataclass
class HarvestOrder:
    """Sell N shares of one instrument: FIFO prefix with a net loss."""
    instrument_id: int
    qty: Decimal            # shares, whole trade lots
    price: Decimal          # RUB per share
    proceeds: Decimal       # qty * price
    pnl: Decimal            # signed; negative = locked loss
    tax_saving: Decimal     # НДФЛ not paid because of this sale
    fee: Decimal            # broker commission on the sell
    lots_sold: int          # how many tax lots the prefix touches
    ldv_risk: bool          # prefix includes lots younger than 3y
    ldv_date: dt.date | None  # earliest unvested ЛДВ date in the prefix
    min_lot: bool = False   # qty was raised to one minimum trade lot


def _prefix(ordered: list[Lot], take: Decimal, price: Decimal,
            marginal_rate: Decimal, fee_bps: Decimal, today: dt.date,
            ldv_warn_days: int) -> tuple[Decimal, Decimal, Decimal, bool, dt.date | None]:
    """Take `take` shares from the FIFO prefix: (qty, pnl, tax_saving,
    ldv_risk, first unvested ldv date). Gains of lots that already earned ЛДВ
    are exempt, so they do not eat the saving."""
    qty = ZERO
    pnl = ZERO
    tax_delta = ZERO
    ldv_risk = False
    ldv_date: dt.date | None = None
    left = take
    for lot in ordered:
        if left <= 0:
            break
        q = min(left, lot.qty_left)
        left -= q
        qty += q
        pl = (price - lot.unit_cost) * q
        pnl += pl
        vested = lot.ldv_date <= today
        if pl > 0 and vested:
            pass                       # ЛДВ: gain is exempt from НДФЛ
        else:
            tax_delta += pl * marginal_rate
        if not vested:
            ldv_risk = True
            if ldv_date is None or lot.ldv_date < ldv_date:
                ldv_date = lot.ldv_date
    return qty, pnl, -tax_delta, ldv_risk, ldv_date


def _order_for(ordered: list[Lot], qty: Decimal, iid: int, price: Decimal,
               marginal_rate: Decimal, fee_bps: Decimal, today: dt.date,
               ldv_warn_days: int, min_lot: bool) -> HarvestOrder:
    """Sell order for `qty` shares taken from the FIFO prefix of `ordered`."""
    got, pnl, saving, risk, ldv_date = _prefix(
        ordered, qty, price, marginal_rate, fee_bps, today, ldv_warn_days)
    left, lots_touched = got, 0
    for lot in ordered:
        if left <= 0:
            break
        left -= lot.qty_left
        lots_touched += 1
    proceeds = price * got
    return HarvestOrder(
        instrument_id=iid, qty=got, price=price, proceeds=proceeds, pnl=pnl,
        tax_saving=saving, fee=proceeds * fee_bps / Decimal(10000),
        lots_sold=lots_touched, ldv_risk=risk, ldv_date=ldv_date, min_lot=min_lot,
    )


def harvest_orders(
    lots: list[Lot],
    price_rub: dict[int, Decimal],
    lot_sizes: dict[int, int],
    target_loss: Decimal,
    marginal_rate: Decimal,
    fee_bps: Decimal,
    today: dt.date,
    ldv_warn_days: int = 90,
) -> list[HarvestOrder]:
    """Best sell orders to lock losses.

    For each instrument the best FIFO prefix (maximum net loss) is found,
    orders are ranked by tax saved per ruble of turnover and taken greedily
    until `target_loss` is locked (0 = no cap, harvest everything).
    Quantities are rounded down to whole trade lots (MOEX trades lots).
    """
    by_inst: dict[int, list[Lot]] = defaultdict(list)
    for lot in lots:
        if lot.qty_left > 0:
            by_inst[lot.instrument_id].append(lot)

    scored: list[tuple[Decimal, int, Decimal, list[Lot], int]] = []
    for iid, group in by_inst.items():
        price = price_rub.get(iid)
        if price is None or price <= 0:
            continue
        ordered = sorted(group, key=lambda l: (l.opened_at, l.buy_op_id or 0))
        lot_size = max(1, lot_sizes.get(iid, 1))
        best_qty, best_saving = ZERO, ZERO
        run_qty, run_saving = ZERO, ZERO
        for lot in ordered:
            run_qty += lot.qty_left
            pl = (price - lot.unit_cost) * lot.qty_left
            vested = lot.ldv_date <= today
            run_saving += ZERO if (pl > 0 and vested) else -pl * marginal_rate
            if run_saving > best_saving:
                best_qty, best_saving = run_qty, run_saving
        if best_qty <= 0 or best_saving <= 0:
            continue
        turnover = price * best_qty
        scored.append((best_saving / turnover, iid, best_qty, ordered, lot_size))

    scored.sort(key=lambda x: x[0], reverse=True)
    out: list[HarvestOrder] = []
    remaining = target_loss if target_loss and target_loss > 0 else None
    for _eff, iid, qty_pref, ordered, lot_size in scored:
        if remaining is not None and remaining <= 0:
            break
        price = price_rub[iid]
        qty = (qty_pref // lot_size) * lot_size
        min_lot = False
        if qty <= 0:                       # gap smaller than one lot: take one lot
            qty, min_lot = Decimal(lot_size), True

        order = _order_for(ordered, qty, iid, price, marginal_rate, fee_bps,
                           today, ldv_warn_days, min_lot)
        if order.qty <= 0 or order.tax_saving <= 0:
            continue
        if remaining is not None and -order.pnl > remaining:
            # trim to the target loss, keeping whole lots; when even one lot
            # locks more than the target, sell that one lot (closest fit)
            scaled = int((qty * (remaining / -order.pnl)) // lot_size) * lot_size
            min_lot = min_lot or scaled <= 0
            qty = Decimal(scaled) if scaled > 0 else Decimal(lot_size)
            order = _order_for(ordered, qty, iid, price, marginal_rate, fee_bps,
                               today, ldv_warn_days, min_lot)
            if order.qty <= 0 or order.tax_saving <= 0:
                continue
        out.append(order)
        if remaining is not None:
            remaining += order.pnl        # pnl is negative: locks loss
    return out
