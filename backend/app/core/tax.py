"""Tax engine: separate bases, НДФЛ brackets, harvest candidates, ЛДВ.

RU specifics encoded here:
* bases are offset only within themselves (market / non_market / derivatives);
* dividends form a separate base and are NOT reduced by securities losses;
* losses of past years may be carried forward up to `loss_carryforward_years`
  years and only via 3-НДФЛ (applied here on request);
* no wash-sale rule in RF: sell-and-buy-back same day is allowed;
* ЛДВ (3-year holding) exempts capital gains — conflicts with harvesting,
  so lots near their ЛДВ date are flagged.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from app.core.fifo import Lot, Match

ZERO = Decimal(0)
RUB = Decimal(1)


def realized_by_base(matches: list[Match], year: int) -> dict[str, Decimal]:
    """Net realized P&L per tax base for a year."""
    out: dict[str, Decimal] = {}
    for m in matches:
        if m.year != year:
            continue
        out[m.base_kind] = out.get(m.base_kind, ZERO) + m.pnl
    return out


def dividend_income(dividend_ops: list[tuple[int, Decimal]], year: int) -> Decimal:
    """Sum of dividend/coupon cash flows of a year (dividend_ops: (date, amount))."""
    return sum((a for d, a in dividend_ops if d.year == year), ZERO)


def apply_brackets(base: Decimal, brackets: list[tuple[float | None, float]]) -> Decimal:
    """Progressive НДФЛ on a positive base; brackets = [(upper_rub|None, rate), ...]."""
    if base <= 0:
        return ZERO
    tax = ZERO
    prev = Decimal(0)
    for upper, rate in brackets:
        cap = Decimal(upper) if upper is not None else None
        slice_hi = min(base, cap) if cap is not None else base
        if slice_hi > prev:
            tax += (slice_hi - prev) * Decimal(str(rate))
            prev = slice_hi
        if cap is not None and base <= cap:
            break
    return tax.quantize(RUB)


@dataclass
class YearTaxSummary:
    year: int
    bases: dict[str, Decimal]            # net base per base_kind
    losses_used: dict[str, Decimal]      # carryforward applied per base
    dividends: Decimal
    tax_by_base: dict[str, Decimal]
    total_tax: Decimal

    @property
    def tax_reserve_rub(self) -> Decimal:
        return self.total_tax


def year_summary(
    year: int,
    matches: list[Match],
    dividends: Decimal,
    brackets: list[tuple[float | None, float]],
    carryforward: dict[str, Decimal] | None = None,  # base_kind -> positive loss avail
) -> YearTaxSummary:
    bases = realized_by_base(matches, year)
    losses_used: dict[str, Decimal] = {}
    tax_by_base: dict[str, Decimal] = {}
    total = ZERO

    for base_kind, net in list(bases.items()):
        if net >= 0 and carryforward:
            avail = carryforward.get(base_kind, ZERO)
            used = min(net, avail)
            if used > 0:
                losses_used[base_kind] = used
                net -= used
                bases[base_kind] = net
        t = apply_brackets(net, brackets)
        tax_by_base[base_kind] = t
        total += t

    div_tax = apply_brackets(dividends, brackets)
    tax_by_base["dividends"] = div_tax
    total += div_tax

    return YearTaxSummary(
        year=year, bases=bases, losses_used=losses_used, dividends=dividends,
        tax_by_base=tax_by_base, total_tax=total,
    )


# ---------------- harvest ----------------

@dataclass
class HarvestCandidate:
    instrument_id: int
    lot_index: int                 # index in the lots list passed in
    qty_open: Decimal
    unit_cost: Decimal
    price: Decimal                 # current, RUB
    unrealized_per_unit: Decimal   # negative
    max_loss_if_sold: Decimal      # positive: loss locked if whole lot sold
    loss_per_rub_sold: Decimal     # "how much loss do I lock per ruble sold"
    suggested_qty: Decimal         # capped to zero out the positive base
    round_trip_cost_rub: Decimal   # commissions + spread estimate
    net_gain_rub: Decimal          # tax saved - round-trip cost
    ldv_date: dt.date
    ldv_risk: bool                 # sells a lot younger than 3y near ЛДВ

    @property
    def tax_saving_rub(self) -> Decimal:
        return self._saving

    _saving: Decimal = ZERO


def harvest_candidates(
    lots: list[Lot],
    price_rub: dict[int, Decimal],
    positive_base: Decimal,
    marginal_rate: Decimal,
    fee_bps: Decimal,
    spread_bps: Decimal,
    today: dt.date,
    ldv_warn_days: int = 90,
    min_net_gain: Decimal = ZERO,
) -> list[HarvestCandidate]:
    """Rank open losing lots by tax value; cap total suggested loss to
    `positive_base` so the (market) base goes to ~zero.

    price_rub must be RUB-converted current price per *share*.
    """
    out: list[HarvestCandidate] = []
    remaining_base = positive_base

    scored: list[tuple[Lot, int, Decimal]] = []
    for i, lot in enumerate(lots):
        if lot.qty_left <= 0:
            continue
        price = price_rub.get(lot.instrument_id)
        if price is None or price <= 0:
            continue
        per_unit = price - lot.unit_cost
        if per_unit >= 0:
            continue
        scored.append((lot, i, per_unit))

    # best first: largest loss per ruble of turnover = (cost-price)/price
    def ratio(item):
        lot, _, per_unit = item
        return (-per_unit) / lot.unit_cost

    for lot, i, per_unit in sorted(scored, key=ratio, reverse=True):
        price = price_rub[lot.instrument_id]
        max_loss = (-per_unit) * lot.qty_left
        price * lot.qty_left
        loss_per_rub = (-per_unit) / price
        # how much of this lot to sell to zero the base
        qty_to_base = lot.qty_left
        if remaining_base > 0 and loss_per_rub > 0:
            rub_needed = remaining_base / loss_per_rub
            qty_to_base = min(lot.qty_left, (rub_needed / price).to_integral_value())
        if qty_to_base <= 0:
            continue
        turnover = price * qty_to_base
        loss_locked = (-per_unit) * qty_to_base
        fee = turnover * fee_bps / Decimal(10000)
        spread = turnover * spread_bps / Decimal(10000)
        rt_cost = fee * 2 + spread          # sell + buy-back fees, one-way spread
        saving = loss_locked * marginal_rate
        c = HarvestCandidate(
            instrument_id=lot.instrument_id, lot_index=i,
            qty_open=lot.qty_open, unit_cost=lot.unit_cost, price=price,
            unrealized_per_unit=per_unit, max_loss_if_sold=max_loss,
            loss_per_rub_sold=loss_per_rub, suggested_qty=qty_to_base,
            round_trip_cost_rub=rt_cost, net_gain_rub=saving - rt_cost,
            ldv_date=lot.ldv_date,
            ldv_risk=(lot.ldv_date - today).days <= ldv_warn_days,
        )
        c._saving = saving
        if c.net_gain_rub >= min_net_gain:
            out.append(c)
            remaining_base -= min(loss_locked, remaining_base)
            if remaining_base <= 0:
                break
    return out


def ldv_alerts(lots: list[Lot], today: dt.date, window_days: int = 90) -> list[Lot]:
    """Open lots whose ЛДВ date is in the near future — don't sell before it."""
    return [
        l for l in lots
        if l.qty_left > 0 and 0 <= (l.ldv_date - today).days <= window_days
    ]
