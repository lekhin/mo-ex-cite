import datetime as dt
from decimal import Decimal as D

from app.core.fifo import Op, build_fifo, positions_from_ops


def op(id_, kind, when, qty, payment, acc=1, inst=1, fee=D(0)):
    return Op(id=id_, account_id=acc, instrument_id=inst, kind=kind,
              traded_at=when, qty=qty, payment=payment, commission=fee)


T = dt.datetime


def test_fifo_basic_and_fee_in_cost():
    ops = [
        op(1, "buy", T(2024, 1, 10, 12), D(10), D(-1055)),   # 100/share + 5 fee
        op(2, "buy", T(2024, 2, 10, 12), D(5), D(-525)),     # 105/share
        op(3, "sell", T(2024, 3, 10, 12), D(12), D(1320)),   # 110/share
    ]
    r = build_fifo(ops)
    assert len(r.lots) == 2
    assert r.lots[0].unit_cost == D("105.5")
    # FIFO: 10 from lot1 @105.5, 2 from lot2 @105
    assert r.matches[0].lot_id == 1 and r.matches[0].qty == D(10)
    assert r.matches[1].lot_id == 2 and r.matches[1].qty == D(2)
    assert r.matches[0].cost == D(1055)
    assert r.matches[0].proceeds == D(1100)
    assert r.matches[0].pnl == D(45)
    assert r.matches[1].proceeds == D(220)
    assert r.matches[1].cost == D(210)
    assert r.open_qty(1, 1) == D(3)


def test_partial_sell_keeps_lot_open():
    ops = [op(1, "buy", T(2024, 1, 10), D(10), D(-1000)),
           op(2, "sell", T(2024, 6, 1), D(4), D(480))]
    r = build_fifo(ops)
    assert r.lots[0].qty_left == D(6)
    assert r.matches[0].pnl == D(80)


def test_ldv_date_three_years():
    ops = [op(1, "buy", T(2023, 3, 1, 12), D(1), D(-100))]
    r = build_fifo(ops)
    assert r.lots[0].ldv_date == dt.date(2026, 3, 1)


def test_ldv_feb29():
    ops = [op(1, "buy", T(2024, 2, 29, 12), D(1), D(-100))]
    r = build_fifo(ops)
    assert r.lots[0].ldv_date == dt.date(2027, 2, 28)


def test_unmatched_sell_gap():
    ops = [op(1, "sell", T(2024, 1, 10), D(5), D(500))]
    r = build_fifo(ops)
    assert len(r.matches) == 1
    assert r.matches[0].lot_id is None
    assert r.matches[0].proceeds == D(500)


def test_commission_column_added_to_basis():
    """Real T-API shape: payment excludes fee, commission column carries it;
    a parallel fee operation handles the cash but never enters FIFO."""
    ops = [
        op(1, "buy", T(2024, 1, 10), D(10), D(-1000), fee=D(5)),    # cost 100.5
        op(2, "fee", T(2024, 1, 10), D(0), D(-5)),                  # cash only
        op(3, "sell", T(2024, 5, 10), D(10), D(1200), fee=D(6)),    # net 1194
    ]
    r = build_fifo(ops)
    assert r.lots[0].unit_cost == D("100.5")
    m = r.matches[0]
    assert m.proceeds == D(1194) and m.cost == D(1005)
    assert m.pnl == D(189)


def test_positions_and_cash():
    ops = [
        op(1, "buy", T(2024, 1, 1), D(10), D(-1000)),
        op(2, "sell", T(2024, 2, 1), D(4), D(440)),
        Op(id=3, account_id=1, instrument_id=1, kind="dividend",
           traded_at=T(2024, 3, 1), qty=D(0), payment=D(100)),
    ]
    qty, cash = positions_from_ops(ops)
    assert qty[(1, 1)] == D(6)
    assert cash[1] == D(-460)
