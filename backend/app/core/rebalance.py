"""Rebalance plan: lot-aware, cash-first, tax-aware.

Policy (from the spec):
* prefer rebalancing with fresh deposits (buys only);
* sell only when relative drift exceeds the threshold;
* never suggest selling lots protected by ЛДВ near their date;
* everything in whole lots — MOEX trades lots, not fractions.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal

ZERO = Decimal(0)
D = Decimal


@dataclass
class Holding:
    ticker: str
    instrument_id: int
    qty: Decimal
    price_rub: Decimal       # per share
    lot: int                 # shares per lot
    fee_bps: Decimal = Decimal("0.05")
    ldv_protected_qty: Decimal = ZERO   # qty in lots with ЛДВ date in the future


@dataclass
class Action:
    ticker: str
    side: str                # buy|sell
    lots: int
    qty: Decimal
    est_price_rub: Decimal
    est_value_rub: Decimal
    est_fee_rub: Decimal
    reason: str


@dataclass
class RebalancePlan:
    buys: list[Action] = field(default_factory=list)
    sells: list[Action] = field(default_factory=list)
    leftover_cash_rub: Decimal = ZERO

    @property
    def total_fees_rub(self) -> Decimal:
        return sum((a.est_fee_rub for a in self.buys + self.sells), ZERO)


def _fee(value: Decimal, fee_bps: Decimal) -> Decimal:
    return value * fee_bps / Decimal(10000)


def allocate_proportional(
    holdings: list[Holding],
    targets: dict[str, float],
    base: Decimal,
    cash_to_invest: Decimal,
    overshoot: Decimal = Decimal("1.10"),
    values: dict[str, Decimal] | None = None,
) -> tuple[list[Action], Decimal]:
    """Fill index gaps proportionally: every round buys one lot of each name
    that is still below its target (most deficient first) until the deposit is
    spent. A deposit then spreads over the index instead of piling into the
    single biggest gap; names at ~overshoot*target stop taking money.

    `values` — текущая стоимость имён (₽); передаётся, когда стоимость нужно
    считать не из одной позиции (например, привилегированные слиты с обычными).

    Returns (buy actions, leftover cash incl. fees)."""
    val = dict(values) if values is not None \
        else {h.ticker: h.qty * h.price_rub for h in holdings}
    tgt = {h.ticker: base * D(targets.get(h.ticker, 0.0)) for h in holdings}
    remaining = cash_to_invest
    lots: dict[str, int] = {}
    while remaining > 0:
        bought = False
        cands = sorted(
            (h for h in holdings
             if tgt.get(h.ticker, ZERO) > 0
             and val.get(h.ticker, ZERO) < tgt[h.ticker] * overshoot),
            key=lambda h: (tgt[h.ticker] - val[h.ticker]) / tgt[h.ticker],
            reverse=True,
        )
        for h in cands:
            lot_value = h.price_rub * h.lot
            if lot_value <= 0 or lot_value > remaining:
                continue
            val[h.ticker] += lot_value
            remaining -= lot_value
            lots[h.ticker] = lots.get(h.ticker, 0) + 1
            bought = True
        if not bought:
            break
    return _actions(holdings, lots, cash_to_invest)


def allocate_targeted(
    holdings: list[Holding],
    targets: dict[str, float],
    base: Decimal,
    cash_to_invest: Decimal,
    overshoot: Decimal = Decimal("1.05"),
    values: dict[str, Decimal] | None = None,
) -> tuple[list[Action], Decimal]:
    """Целенаправленная стратегия: деньги льются в самую большую дыру (в ₽)
    до её закрытия, затем в следующую. Меньше заявок и комиссий, портфель
    сходится к индексу за несколько крупных пополнений, но после одного
    пополнения структура косее, чем у пропорциональной."""
    val = dict(values) if values is not None \
        else {h.ticker: h.qty * h.price_rub for h in holdings}
    tgt = {h.ticker: base * D(targets.get(h.ticker, 0.0)) for h in holdings}
    remaining = cash_to_invest
    lots: dict[str, int] = {}
    while remaining > 0:
        open_gaps = [h for h in holdings
                     if tgt.get(h.ticker, ZERO) > 0
                     and val.get(h.ticker, ZERO) < tgt[h.ticker] * overshoot]
        if not open_gaps:
            break
        h = max(open_gaps,
                key=lambda h: tgt[h.ticker] - val[h.ticker])  # Крупнейшая дыра в ₽
        lot_value = h.price_rub * h.lot
        if lot_value <= 0 or lot_value > remaining:
            break                      # дыра есть, но лот уже не влезает
        val[h.ticker] += lot_value
        remaining -= lot_value
        lots[h.ticker] = lots.get(h.ticker, 0) + 1
    return _actions(holdings, lots, cash_to_invest)


def _actions(holdings: list[Holding], lots: dict[str, int],
             cash_to_invest: Decimal) -> tuple[list[Action], Decimal]:
    actions: list[Action] = []
    for h in holdings:
        n = lots.get(h.ticker, 0)
        if not n:
            continue
        qty = Decimal(n) * h.lot
        value = h.price_rub * qty
        actions.append(Action(h.ticker, "buy", n, qty, h.price_rub, value,
                              _fee(value, h.fee_bps), "докупка до веса индекса"))
    actions.sort(key=lambda a: a.est_value_rub, reverse=True)
    spent = sum((a.est_value_rub + a.est_fee_rub for a in actions), ZERO)
    return actions, max(cash_to_invest - spent, ZERO)


def plan_rebalance(
    holdings: list[Holding],
    targets: dict[str, float],          # renormalized weights 0..1
    cash_to_invest: Decimal,
    drift_threshold: float = 0.20,      # relative
    total_portfolio_rub: Decimal | None = None,
    protect_ldv: bool = True,
) -> RebalancePlan:
    sec_total = sum((h.qty * h.price_rub for h in holdings), ZERO)
    base = total_portfolio_rub if total_portfolio_rub is not None else sec_total + cash_to_invest
    plan = RebalancePlan()

    # 1) sells: overweight beyond relative threshold
    for h in holdings:
        wt = targets.get(h.ticker, 0.0)
        v = h.qty * h.price_rub
        wa = float(v / base) if base > 0 else 0.0
        if wt > 0:
            rel = (wa - wt) / wt
            if rel > drift_threshold:
                target_v = base * Decimal(str(wt))
                excess = v - target_v
                lot_value = h.price_rub * h.lot
                n_lots = math.floor(excess / lot_value) if lot_value > 0 else 0
                # never sell more than we may (LDV protection)
                sellable_qty = h.qty - (h.ldv_protected_qty if protect_ldv else ZERO)
                n_lots = min(n_lots, int(sellable_qty // h.lot))
                if n_lots > 0:
                    qty = Decimal(n_lots) * h.lot
                    val = qty * h.price_rub
                    plan.sells.append(Action(
                        h.ticker, "sell", n_lots, qty, h.price_rub, val,
                        _fee(val, h.fee_bps),
                        f"вес {wa:.1%} > цели {wt:.1%} на {rel:.0%}",
                    ))
                    cash_to_invest += val - _fee(val, h.fee_bps)

    # 2) buys: fill underweights with cash, lot-rounded, biggest gap first
    gaps: list[tuple[Holding, Decimal]] = []
    for h in holdings:
        wt = targets.get(h.ticker, 0.0)
        v = h.qty * h.price_rub
        target_v = base * Decimal(str(wt))
        if target_v > v:
            gaps.append((h, target_v - v))
    for t, wt in targets.items():
        if not any(h.ticker == t for h in holdings) and wt > 0:
            gaps.append((None, base * Decimal(str(wt))))  # unknown instrument, skip in v1
    gaps.sort(key=lambda x: x[1], reverse=True)

    remaining = cash_to_invest
    for h, gap in gaps:
        if h is None or remaining <= 0:
            continue
        lot_value = h.price_rub * h.lot
        if lot_value <= 0:
            continue
        n_lots = min(math.floor(remaining / lot_value),
                     math.floor(gap / lot_value) + 1)  # +1 lot allowed to close the gap
        while n_lots > 0 and h.price_rub * (h.qty + Decimal(n_lots) * h.lot) > (
                base * Decimal(str(targets.get(h.ticker, 0.0))) * Decimal("1.10")):
            n_lots -= 1  # don't overshoot target by more than 10%
        if n_lots > 0:
            qty = Decimal(n_lots) * h.lot
            val = qty * h.price_rub
            fee = _fee(val, h.fee_bps)
            if val + fee <= remaining:
                plan.buys.append(Action(
                    h.ticker, "buy", n_lots, qty, h.price_rub, val, fee,
                    "докупка пополнением",
                ))
                remaining -= val + fee

    plan.leftover_cash_rub = remaining
    return plan
