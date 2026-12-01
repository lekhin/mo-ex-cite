import datetime as dt
from decimal import Decimal as D

from app.core.fifo import Lot, Match
from app.core.tax import (
    apply_brackets,
    harvest_candidates,
    ldv_alerts,
    realized_by_base,
    year_summary,
)

BRACKETS = [(2_400_000.0, 0.13), (5_000_000.0, 0.15), (None, 0.18)]


def m(sell, lot, qty, proceeds, cost, year=2026, base="market"):
    return Match(sell_op_id=sell, lot_id=lot, qty=qty, proceeds=proceeds,
                 cost=cost, held_days=100, year=year, base_kind=base)


def test_brackets_progressive():
    # 2.4M*13% + 1M*15% = 312k + 150k
    assert apply_brackets(D(3400000), BRACKETS) == D(462000)
    assert apply_brackets(D(1000000), BRACKETS) == D(130000)
    assert apply_brackets(D(-5), BRACKETS) == D(0)


def test_realized_by_base_separates_bases():
    ms = [m(1, 1, D(1), D(1000), D(500)),
          m(2, 1, D(1), D(100), D(300)),
          m(3, 1, D(1), D(200), D(100), base="dividends")]
    r = realized_by_base(ms, 2026)
    assert r["market"] == D(300)
    assert r["dividends"] == D(100)


def test_year_summary_dividends_not_reduced_by_losses():
    ms = [m(1, 1, D(1), D(1000), D(3000))]  # loss -2000 in market
    s = year_summary(2026, ms, dividends=D(10000), brackets=BRACKETS)
    assert s.bases["market"] == D(-2000)
    assert s.tax_by_base["market"] == D(0)
    assert s.tax_by_base["dividends"] == D(1300)  # dividends taxed in full


def test_year_summary_uses_carryforward():
    ms = [m(1, 1, D(1), D(3000), D(1000))]  # +2000
    s = year_summary(2026, ms, D(0), BRACKETS, {"market": D(1500)})
    assert s.bases["market"] == D(500)
    assert s.losses_used["market"] == D(1500)


def lot(qty_left, unit_cost, opened, inst=1):
    return Lot(account_id=1, instrument_id=inst, buy_op_id=1, opened_at=opened,
               qty_open=qty_left, qty_left=qty_left, unit_cost=unit_cost,
               ldv_date=Lot.ldv_for(opened))


def test_harvest_ranks_by_loss_per_rub_and_caps_base():
    today = dt.date(2026, 11, 1)
    lots = [
        lot(D(10), D(100), dt.datetime(2025, 1, 1), inst=1),   # price 90 → -10/u
        lot(D(10), D(200), dt.datetime(2025, 1, 1), inst=2),   # price 100 → -100/u
    ]
    prices = {1: D(90), 2: D(100)}
    cands = harvest_candidates(lots, prices, positive_base=D(500),
                               marginal_rate=D("0.13"), fee_bps=D(5),
                               spread_bps=D(5), today=today)
    assert cands, "should find candidates"
    assert cands[0].instrument_id == 2      # deeper loss ratio first
    total_loss = sum(c.suggested_qty * (-c.unrealized_per_unit) for c in cands)
    assert total_loss <= D(500) + D(200)  # capped (per-unit rounding slack)
    for c in cands:
        assert c.net_gain_rub == c.tax_saving_rub - c.round_trip_cost_rub


def test_harvest_skips_profitable():
    today = dt.date(2026, 11, 1)
    lots = [lot(D(10), D(100), dt.datetime(2025, 1, 1))]
    assert harvest_candidates(lots, {1: D(150)}, D(1000), D("0.13"),
                              D(5), D(5), today) == []


def test_ldv_alerts_window():
    today = dt.date(2026, 1, 1)
    l_soon = lot(D(5), D(10), dt.datetime(2023, 3, 1))   # ldv 2026-03-01
    l_far = lot(D(5), D(10), dt.datetime(2025, 12, 1))   # ldv 2028-12-01
    alerts = ldv_alerts([l_soon, l_far], today, window_days=90)
    assert [l.ldv_date for l in alerts] == [dt.date(2026, 3, 1)]
