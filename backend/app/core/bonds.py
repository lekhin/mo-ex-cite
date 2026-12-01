"""Bond math: НКД (accrued coupon), YTM, duration.

Valuation rule (spec): value = qty * current_nominal * price% / 100 + НКД * qty.
Amortization changes current_nominal — handled by keeping bond_params fresh.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

ZERO = Decimal(0)


def accrued_interest(coupon_amount: Decimal, prev_coupon: dt.date,
                     next_coupon: dt.date, on_date: dt.date) -> Decimal:
    """Flat accrued (plain-vanilla) accrued coupon per bond.

    coupon_amount — per bond for the period, same currency as nominal.
    """
    period = (next_coupon - prev_coupon).days
    passed = (on_date - prev_coupon).days
    if period <= 0 or passed <= 0:
        return ZERO
    if passed >= period:
        return coupon_amount
    return coupon_amount * Decimal(passed) / Decimal(period)


def accrued_from_schedule(schedule: list[tuple[dt.date, Decimal]],
                          on_date: dt.date) -> Decimal:
    """НКД from a (pay_date, per_bond_amount) schedule: accrual of the coupon
    whose pay_date is the first one strictly after on_date."""
    future = sorted(s for s in schedule if s[0] > on_date)
    if not future:
        return ZERO
    next_date, amount = future[0]
    idx = [d for d, _ in sorted(schedule)].index(next_date)
    prev_date = sorted(schedule)[idx - 1][0] if idx > 0 else None
    if prev_date is None:
        return ZERO
    return accrued_interest(amount, prev_date, next_date, on_date)


@dataclass
class BondAnalytics:
    ytm: float | None
    macaulay_duration: float | None
    modified_duration: float | None


def ytm(cashflows: list[tuple[dt.date, Decimal]], dirty_price: Decimal,
        valuation: dt.date) -> float | None:
    """Yield to maturity from a cashflow list (includes redemption as last cf).
    Bisection on price(y) = sum(cf/(1+y)^(t/365)) - dirty."""
    if not cashflows:
        return None
    t = lambda d: (d - valuation).days / 365.0
    if min(t(d) for d, _ in cashflows) < 0:
        return None

    def price(y: float) -> float:
        return sum(float(cf) / (1.0 + y) ** t(d) for d, cf in cashflows)

    lo, hi = -0.9, 5.0
    p_lo, p_hi = price(lo) - float(dirty_price), price(hi) - float(dirty_price)
    if p_lo * p_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        v = price(mid) - float(dirty_price)
        if abs(v) < 1e-6:
            return mid
        if v * p_lo <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def macaulay_duration(cashflows: list[tuple[dt.date, Decimal]], y: float,
                      valuation: dt.date) -> float | None:
    if not cashflows:
        return None
    t = lambda d: (d - valuation).days / 365.0
    pv = sum(float(cf) / (1.0 + y) ** t(d) for d, cf in cashflows)
    if pv <= 0:
        return None
    return sum(t(d) * float(cf) / (1.0 + y) ** t(d) for d, cf in cashflows) / pv


def modified_duration(mac: float | None, y: float) -> float | None:
    if mac is None:
        return None
    return mac / (1.0 + y)


def clean_value_rub(qty: Decimal, current_nominal_rub: Decimal, price_pct: Decimal,
                    nkd_per_bond_rub: Decimal) -> Decimal:
    """Position value in RUB: qty * nominal * price%/100 + НКД*qty."""
    return qty * current_nominal_rub * price_pct / Decimal(100) + nkd_per_bond_rub * qty


def ytm_after_tax(ytm_gross: float | None, tax_rate: float = 0.13,
                  coupons_taxable: bool = True,
                  redemption_gain_taxable: bool = True) -> float | None:
    """Rough YTM net of 13%: tax coupons (and price gain vs nominal)."""
    if ytm_gross is None:
        return None
    # split approximation: assume the yield is coupon-driven unless the bond
    # trades far from par — good enough for a personal tracker screen.
    return ytm_gross * (1 - (tax_rate if coupons_taxable else 0.0))


# --- рейтинги (АКРА / Эксперт РА, шкала совпадает с международной) ---
# Ранг больше = надежнее. «AAA(RU)», «AAA» → один и тот же ранг.
_LADDER: tuple[str, ...] = (
    "SD", "D", "C", "CC", "CCC-", "CCC", "CCC+",
    "B-", "B", "B+", "BB-", "BB", "BB+",
    "BBB-", "BBB", "BBB+", "A-", "A", "A+",
    "AA-", "AA", "AA+", "AAA",
)   # worst → best
RATING_RANKS: dict[str, int] = {lv: i for i, lv in enumerate(_LADDER)}
_INVEST_GRADE = "BBB-"  # порог инвестиционного класса
INVEST_GRADE_RANK = RATING_RANKS[_INVEST_GRADE]   # 13


def rating_rank(level: str | None) -> int | None:
    """Позиция рейтинга на шкале (больше = надежнее). None если не распознан.

    SD=0 ... BBB-=13 ... AAA=22. Инвестиционный класс — rank >= 13."""
    if not level:
        return None
    lv = level.upper().replace("(RU)", "").replace("(РФ)", "").strip()
    lv = lv.replace("А", "A").replace("В", "B").replace("С", "C")  # кириллица
    return RATING_RANKS.get(lv)


def best_rating(ratings: list[dict]) -> tuple[str | None, str | None, dt.date | None]:
    """Лучший действующий рейтинг из списка агентства: берём самую свежую
    запись каждого агентства и выбираем наивысший ранг (при равенстве —
    свежую). Возвращает (уровень, агентство, дата)."""
    latest: dict[str, dict] = {}
    for r in ratings or []:
        if not r.get("ratingLevel"):
            continue
        ag = r.get("agencyName") or ""
        cur = latest.get(ag)
        if cur is None or str(r.get("ratingDate", "")) > str(cur.get("ratingDate", "")):
            latest[ag] = r
    best: dict | None = None
    best_rank = -1
    for r in latest.values():
        rk = rating_rank(r.get("ratingLevel")) or 0
        if rk > best_rank:
            best, best_rank = r, rk
    if best is None:
        return None, None, None
    d = None
    if best.get("ratingDate"):
        try:
            d = dt.date.fromisoformat(str(best["ratingDate"])[:10])
        except ValueError:
            pass
    return best["ratingLevel"], best.get("agencyName"), d


def is_investment_grade(level: str | None) -> bool:
    rank = rating_rank(level)
    return rank is not None and rank >= INVEST_GRADE_RANK
