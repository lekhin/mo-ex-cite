from decimal import Decimal as D

from app.core.index import coverage_of, drift, trim_weights
from app.core.rebalance import Holding, plan_rebalance

W = {"SBER": 15.0, "GAZP": 10.0, "LKOH": 8.0, "TATN": 6.0, "GMKN": 5.0,
     "MICEX-": 0.4, "TRASH": 0.3, "TAIL": 0.2}


def test_trim_coverage_and_renorm():
    t = trim_weights(W, coverage=0.9)
    acc = sum(W[k] for k in t) / sum(W.values())
    assert acc >= 0.9
    assert abs(sum(t.values()) - 1.0) < 1e-9
    assert "TAIL" not in t and "SBER" in t


def test_trim_min_weight():
    t = trim_weights(W, coverage=1.0, min_weight_pct=1.0)
    assert "MICEX-" not in t and "TRASH" not in t


def test_drift_rows():
    values = {"SBER": D(100000), "GAZP": D(50000), "CASHISH": D(10000)}
    targets = {"SBER": 0.15, "GAZP": 0.30, "LKOH": 0.10}
    rows = drift(values, targets)
    by = {r.ticker: r for r in rows}
    assert abs(by["SBER"].weight_actual - 100000 / 160000) < 1e-9
    assert by["GAZP"].abs_diff > 0            # overweight (31.25% vs 30%)
    assert by["LKOH"].value_rub == D(0)
    assert by["CASHISH"].weight_target == 0.0
    assert abs(by["SBER"].target_value_rub - D(24000)) < D(1)


def test_coverage_of():
    values = {"SBER": D(1), "GAZP": D(1)}
    c = coverage_of(values, {"SBER": 15.0, "GAZP": 10.0, "LKOH": 8.0})
    assert abs(c - 25 / 33) < 1e-9


def _h(t, qty, price, lot=1):
    return Holding(ticker=t, instrument_id=1, qty=qty, price_rub=price, lot=lot)


def test_rebalance_cash_first_buys_lots():
    holdings = [_h("SBER", D(100), D(300), lot=10)]
    targets = {"SBER": 0.5, "GAZP": 0.5}
    plan = plan_rebalance(holdings, targets, cash_to_invest=D(50000))
    assert plan.sells == []
    assert all(a.lots >= 1 for a in plan.buys)
    assert all((a.qty % 10) == 0 for a in plan.buys)  # whole lots
    assert sum(a.est_value_rub for a in plan.buys) <= D(50000)


def test_rebalance_sells_only_over_threshold():
    # SBER is 2x target weight
    holdings = [_h("SBER", D(100), D(1000), lot=1)]
    targets = {"SBER": 0.25}
    plan = plan_rebalance(holdings, targets, cash_to_invest=D(0),
                          drift_threshold=0.20)
    assert len(plan.sells) == 1
    assert plan.sells[0].side == "sell"
    # after selling, weight still above target*1.2 or sold down to floor
    remaining = D(100) - plan.sells[0].qty
    assert remaining > 0


def test_rebalance_ldv_protection():
    holdings = [_h("SBER", D(100), D(1000), lot=1)]
    holdings[0].ldv_protected_qty = D(100)   # all lots under LDV
    targets = {"SBER": 0.25}
    plan = plan_rebalance(holdings, targets, cash_to_invest=D(0))
    assert plan.sells == []
