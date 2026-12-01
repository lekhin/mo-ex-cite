import datetime as dt
from decimal import Decimal as D

from app.core.portfolio import Flow, daily_returns, max_drawdown, twr, volatility, xirr


def test_xirr_one_year_10pct():
    flows = [Flow(dt.date(2025, 1, 1), D(-1000)),
             Flow(dt.date(2026, 1, 1), D(1100))]
    r = xirr(flows)
    assert r is not None and abs(r - 0.10) < 1e-3


def test_xirr_needs_two_flows():
    assert xirr([Flow(dt.date(2025, 1, 1), D(-1000))]) is None


def test_twr_flow_ignored():
    series = [(dt.date(2025, 1, 1), D(1000)), (dt.date(2025, 1, 2), D(1100))]
    # deposit arrives at end of day 2 -> does not count as return
    assert abs(twr(series, {dt.date(2025, 1, 2): D(5000)}) - 0.10) < 1e-9


def test_vol_and_drawdown():
    series = [(dt.date(2025, 1, d), D(str(v))) for d, v in
              enumerate([100, 110, 90, 95], start=1)]
    rets = daily_returns(series)
    assert len(rets) == 3
    assert volatility(rets) > 0
    dd = max_drawdown(series)
    assert abs(dd - (1 - 90 / 110)) < 1e-9   # peak 110 -> 90
