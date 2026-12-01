"""Portfolio math: valuation, XIRR, TWR, allocations, risk metrics.

Series/metrics run on pandas (returns, volatility, drawdown, TWR chain,
allocations). Money-sensitive one-off math (FIFO, taxes, lotting) stays
on Decimal — pandas float must never touch tax bases.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

import pandas as pd

ZERO = Decimal(0)


# ---------------- XIRR ----------------

@dataclass
class Flow:
    date: dt.date
    amount: Decimal   # negative = money invested, positive = received


def _npv(rate: float, flows: list[Flow], t0: dt.date) -> float:
    return sum(
        float(f.amount) / (1.0 + rate) ** ((f.date - t0).days / 365.0)
        for f in flows
    )


def xirr(flows: list[Flow], guess_lo: float = -0.9999, guess_hi: float = 10.0) -> float | None:
    """Money-weighted return, annualized. Bisection on NPV."""
    flows = sorted(flows, key=lambda f: f.date)
    if len(flows) < 2:
        return None
    t0 = flows[0].date
    if _npv(guess_lo, flows, t0) * _npv(guess_hi, flows, t0) > 0:
        return None  # no root in bracket
    lo, hi = guess_lo, guess_hi
    for _ in range(200):
        mid = (lo + hi) / 2
        v = _npv(mid, flows, t0)
        if abs(v) < 1e-4:
            return mid
        if v * _npv(lo, flows, t0) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def portfolio_xirr(deposits: list[Flow], withdrawals: list[Flow],
                   value: Decimal, value_date: dt.date) -> float | None:
    """XIRR for the investor: deposits negative, withdrawals + final value positive."""
    flows = [Flow(f.date, -f.amount) for f in deposits]
    flows += [Flow(f.date, f.amount) for f in withdrawals]
    if value > 0:
        flows.append(Flow(value_date, value))
    return xirr(flows)


# ---------------- return series (pandas) ----------------

def _series(series: list[tuple[dt.date, Decimal]]) -> pd.Series:
    return pd.Series({d: float(v) for d, v in series}).sort_index()


def _returns(series: list[tuple[dt.date, Decimal]],
             flows: dict[dt.date, Decimal] | None) -> pd.Series:
    """Daily returns with external flows removed.

    External flows are assumed to arrive at END of their day, so they enter
    the base of the NEXT step: r_i = V_i / (V_{i-1} + F_{i-1}) - 1.
    (Flows dated between snapshots are attributed to the next snapshot step.)
    """
    if len(series) < 2:
        return pd.Series(dtype=float)
    s = _series(series)
    if flows:
        f_on = pd.Series(0.0, index=s.index)
        # exact attribution: each flow joins the first snapshot date AFTER it
        for d, amt in flows.items():
            i = s.index.searchsorted(d, side="right")
            if i < len(s.index):
                f_on.iloc[i] += float(amt)
        base = s.shift(1) + f_on.shift(1)
    else:
        base = s.shift(1)
    r = s / base - 1.0
    r = r[base > 0]
    return r


def daily_returns(series: list[tuple[dt.date, Decimal]],
                  flows: dict[dt.date, Decimal] | None = None) -> list[float]:
    return [float(x) for x in _returns(series, flows).dropna()]


def twr(series: list[tuple[dt.date, Decimal]],
        flows: dict[dt.date, Decimal] | None = None) -> float | None:
    """Time-weighted return: chain-linked daily returns with flows stripped."""
    r = _returns(series, flows).dropna()
    if len(r) < 1:
        return None
    return float((1.0 + r).prod() - 1.0)


def volatility(returns: list[float]) -> float | None:
    r = pd.Series(returns, dtype=float)
    if len(r) < 2:
        return None
    return float(r.std(ddof=1) * (252 ** 0.5))


def max_drawdown(series: list[tuple[dt.date, Decimal]]) -> float | None:
    s = _series(series)
    if s.empty:
        return None
    dd = 1.0 - s / s.cummax()
    mdd = float(dd.max())
    return mdd if mdd > 0 else None


def sharpe(returns: list[float], rf_annual: float = 0.15) -> float | None:
    vol = volatility(returns)
    if not vol:
        return None
    mean_daily = float(pd.Series(returns, dtype=float).mean())
    return (mean_daily * 252 - rf_annual) / vol


# ---------------- allocation ----------------

@dataclass
class PositionValue:
    instrument_id: int
    qty: Decimal
    price_rub: Decimal         # per share/unit, RUB
    value_rub: Decimal
    nkd_rub: Decimal = ZERO
    cost_rub: Decimal = ZERO   # open-lot cost of remaining qty

    @property
    def unrealized_rub(self) -> Decimal:
        return self.value_rub - self.cost_rub


def allocate(positions: list[PositionValue],
             key_of: dict[int, str]) -> dict[str, Decimal]:
    """Group position values by an attribute (kind / sector / currency ...)."""
    df = pd.DataFrame([
        {"key": key_of.get(p.instrument_id, "unknown"),
         "value": float(p.value_rub + p.nkd_rub)}
        for p in positions
    ])
    if df.empty:
        return {}
    g = df.groupby("key")["value"].sum()
    # back to Decimal for consistency of the money contract
    return {k: Decimal(str(v)) for k, v in g.items()}


def weights(values: dict[str, Decimal]) -> dict[str, float]:
    s = pd.Series({k: float(v) for k, v in values.items()}, dtype=float)
    total = s.sum()
    if total <= 0:
        return {}
    return (s / total).to_dict()
