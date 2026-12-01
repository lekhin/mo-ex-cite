import datetime as dt
from decimal import Decimal as D

from app.core.bonds import (
    accrued_from_schedule,
    accrued_interest,
    clean_value_rub,
    macaulay_duration,
    ytm,
)


def test_accrued_interest():
    # coupon 44.15 every 182 days, 91 days passed -> half
    a = accrued_interest(D("44.15"), dt.date(2026, 3, 10), dt.date(2026, 9, 8),
                         dt.date(2026, 6, 9))
    assert abs(a - D("22.075")) < D("0.05")


def test_accrued_before_first_or_after_last():
    sched = [(dt.date(2026, 9, 8), D("44.15"))]
    assert accrued_from_schedule(sched, dt.date(2025, 1, 1)) == D(0)
    sched2 = []
    assert accrued_from_schedule(sched2, dt.date(2026, 5, 1)) == D(0)


def test_accrued_from_schedule():
    sched = [(dt.date(2026, 3, 10), D("44.15")), (dt.date(2026, 9, 8), D("44.15"))]
    a = accrued_from_schedule(sched, dt.date(2026, 6, 9))
    assert a > D(20) and a < D(25)


def test_ytm_par_bond():
    val = dt.date(2026, 1, 1)
    cfs = [(dt.date(2026, 7, 1), D(40)), (dt.date(2027, 1, 1), D(1040))]
    y = ytm(cfs, D(1000), val)
    assert y is not None
    # price at par with 80 annual coupons on 1000 -> ytm ~8%
    assert abs(y - 0.08) < 0.005


def test_ytm_discount():
    val = dt.date(2026, 1, 1)
    cfs = [(dt.date(2027, 1, 1), D(1000))]
    y = ytm(cfs, D(900), val)
    assert y is not None and 0.10 < y < 0.12


def test_duration():
    val = dt.date(2026, 1, 1)
    cfs = [(dt.date(2027, 1, 1), D(1040))]
    mac = macaulay_duration(cfs, 0.08, val)
    assert abs(mac - 1.0) < 0.05


def test_clean_value_with_nkd():
    v = clean_value_rub(D(10), D(1000), D("95.5"), D("22.07"))
    assert v == D("9770.70")
