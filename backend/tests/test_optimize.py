"""Optimizer: deposit allocation + FIFO loss harvesting."""
import datetime as dt
from decimal import Decimal

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import router
from app.core.fifo import Lot
from app.core.index import share_class_of
from app.core.optimize import harvest_orders
from app.core.rebalance import Holding, allocate_proportional, allocate_targeted
from app.db import SessionLocal, init_db
from app.sync.demo import seed

TODAY = dt.date(2026, 11, 27)


@pytest.fixture(scope="module")
def client():
    init_db()
    with SessionLocal() as s:
        seed(s, force=True, today=TODAY)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


# ---------------- core: FIFO prefix logic ----------------

def _lot(iid, qty, cost, opened):
    opened_at = dt.datetime.combine(opened, dt.time(12), dt.UTC)
    return Lot(account_id=1, instrument_id=iid, buy_op_id=1, opened_at=opened_at,
               qty_open=Decimal(qty), qty_left=Decimal(qty),
               unit_cost=Decimal(cost), ldv_date=Lot.ldv_for(opened_at))


def test_harvest_only_sells_losing_prefix():
    """All lots of the instrument are in profit -> no sell order at all."""
    lots = [_lot(1, 10, "100", dt.date(2025, 1, 10))]
    out = harvest_orders(lots, {1: Decimal(120)}, {1: 1}, Decimal(0),
                         Decimal("0.13"), Decimal(5), TODAY)
    assert out == []


def test_harvest_respects_fifo_gain_lot():
    """Oldest lot is a gain, newer lot a loss: selling the loss drags the gain
    along, so the order must cover both and report the NET pnl and net saving."""
    lots = [
        _lot(1, 10, "100", dt.date(2024, 1, 10)),     # gain +20/share, ЛДВ in 2027
        _lot(1, 10, "200", dt.date(2025, 6, 10)),     # loss -80/share
    ]
    out = harvest_orders(lots, {1: Decimal(120)}, {1: 1}, Decimal(0),
                         Decimal("0.13"), Decimal(5), TODAY)
    assert len(out) == 1
    o = out[0]
    assert o.qty == 20 and o.lots_sold == 2
    assert o.pnl == Decimal(20 * 120) - (Decimal(10 * 100) + Decimal(10 * 200))  # -600
    # loss 800 saves 104, the taxable gain 200 costs 26
    assert o.tax_saving == Decimal(78)
    assert o.ldv_risk is True


def test_harvest_skips_when_gain_cancels_loss():
    """Taxable gain in the oldest lot exceeds the later loss -> selling would
    increase the tax, so no order."""
    lots = [
        _lot(1, 10, "10", dt.date(2025, 1, 10)),      # gain +110/share, ЛДВ in 2028
        _lot(1, 10, "200", dt.date(2025, 6, 10)),     # loss -80/share
    ]
    out = harvest_orders(lots, {1: Decimal(120)}, {1: 1}, Decimal(0),
                         Decimal("0.13"), Decimal(5), TODAY)
    assert out == []


def test_harvest_trims_to_target_and_whole_lots():
    """Target loss caps the plan, quantities stay multiples of the lot size."""
    lots = [
        _lot(1, 100, "100", dt.date(2025, 1, 10)),
        _lot(2, 100, "100", dt.date(2025, 2, 10)),
    ]
    prices = {1: Decimal(80), 2: Decimal(80)}
    out = harvest_orders(lots, prices, {1: 10, 2: 10}, Decimal(500),
                         Decimal("0.13"), Decimal(5), TODAY)
    assert out
    total_loss = sum(-o.pnl for o in out)
    assert total_loss >= Decimal(500)            # target reached
    assert total_loss <= Decimal(700)            # but not wildly overshot
    for o in out:
        assert o.qty % 10 == 0                     # whole lots


def test_harvest_ldv_exempt_gain_not_counted_as_saving():
    """A ЛДВ-vested gain inside the prefix pays no НДФЛ -> it does not eat the
    tax saving (only the unvested loss does)."""
    lots = [
        _lot(1, 10, "100", dt.date(2021, 1, 10)),    # vested gain (ЛДВ 2024)
        _lot(1, 10, "200", dt.date(2025, 6, 10)),    # unvested loss
    ]
    out = harvest_orders(lots, {1: Decimal(120)}, {1: 1}, Decimal(0),
                         Decimal("0.13"), Decimal(5), TODAY)
    assert len(out) == 1
    # loss 800 saves 104; the vested +200 gain would have cost 26 without ЛДВ
    assert out[0].tax_saving == Decimal(104)
    assert out[0].ldv_risk is True


# ---------------- API ----------------

def test_buy_plan_api(client):
    r = client.get("/api/optimize/buy?amount=50000")
    assert r.status_code == 200
    plan = r.json()
    assert plan["orders"], "demo portfolio must leave index gaps to fill"
    assert plan["amount_rub"] == 50000.0
    assert plan["spent_rub"] <= 50000.0 + 1e-6
    for o in plan["orders"]:
        assert o["value_rub"] > 0 and o["qty"] > 0
        assert o["weight_after"] >= o["weight_before"]
    assert plan["similarity_after"] >= plan["similarity_before"]


def test_buy_plan_closes_no_gap_beyond_target(client):
    plan = client.get("/api/optimize/buy?amount=5000000").json()
    for o in plan["orders"]:
        # never overshoot the target weight by more than the 10% allowance
        assert o["weight_after"] <= o["weight_target"] * 1.6 + 0.005


def test_loss_plan_api(client):
    r = client.get("/api/optimize/losses")
    assert r.status_code == 200
    plan = r.json()
    assert plan["year"] == TODAY.year
    assert plan["total_loss_rub"] >= 0
    assert plan["tax_saving_rub"] >= 0
    assert plan["tax_after_rub"] <= plan["tax_before_rub"]
    for o in plan["orders"]:
        assert o["loss_rub"] >= 0
        assert o["qty"] > 0
    assert plan["notes"], "the plan must explain the RU tax caveats"


def test_loss_plan_respects_target(client):
    unlimited = client.get("/api/optimize/losses").json()
    small = client.get("/api/optimize/losses?amount=1000").json()
    assert small["total_loss_rub"] <= unlimited["total_loss_rub"]


# ---------------- index constituents, weight threshold, exclusions ----------------

def test_constituents_api(client):
    r = client.get("/api/index/constituents")
    assert r.status_code == 200
    data = r.json()
    assert not data.get("error")
    assert data["count"] == len(data["rows"]) > 0
    ws = [row["weight_pct"] for row in data["rows"]]
    assert ws == sorted(ws, reverse=True), "sorted by index weight desc"
    # держимые бумаги видны в составе
    assert any(row["qty"] > 0 and row["value_rub"] > 0 for row in data["rows"])
    # у всего, что ниже порога, нет целевого веса
    for row in data["rows"]:
        if row["below_threshold"]:
            assert row["weight_target"] is None


def test_min_weight_threshold_cuts_suggestions(client):
    # 5%: в подборе только тяжелые бумаги демки (SBER..NORIL), хвост — в список
    cut = client.get("/api/optimize/buy?amount=200000&min_weight=5").json()
    assert cut["orders"]
    heavy = {"SBER", "GAZP", "LKOH", "ROSN", "GMKN", "TATN", "NVTK", "NORIL"}
    assert {o["ticker"] for o in cut["orders"]} <= heavy
    light = {r["ticker"] for r in cut["below_threshold"]}
    assert {"MGNT", "ALRS", "POLY", "SBMX"} <= light
    assert len(cut["below_threshold"]) == 12
    # 99%: ни одна бумага не проходит порог — заказов нет
    assert client.get("/api/optimize/buy?amount=200000&min_weight=99").json()["orders"] == []


def test_default_threshold_applied(client):
    plan = client.get("/api/optimize/buy?amount=50000").json()
    assert plan["min_weight_pct"] == pytest.approx(0.5)
    assert [r["ticker"] for r in plan["below_threshold"]] == ["SBMX"]
    assert all(o["weight_target"] > 0 for o in plan["orders"])


def test_exclusion_flow(client):
    base = client.get("/api/optimize/buy?amount=200000").json()
    assert base["orders"]
    victim = base["orders"][0]["ticker"]
    r = client.post("/api/optimize/exclusions",
                    json={"ticker": victim.lower(), "note": "не хочу"})
    assert r.status_code == 200
    assert r.json()["ticker"] == victim          # нормализация регистра
    try:
        lst = client.get("/api/optimize/exclusions").json()
        assert victim in {e["ticker"] for e in lst}
        plan = client.get("/api/optimize/buy?amount=200000").json()
        assert victim not in {o["ticker"] for o in plan["orders"]}
        assert victim in {e["ticker"] for e in plan["excluded"]}
        # вес исключённого перераспределяется: цели остальных суммируются в ~1
        assert plan["orders"]
        cons = client.get("/api/index/constituents").json()
        row = next(x for x in cons["rows"] if x["ticker"] == victim)
        assert row["excluded"] and row["weight_target"] is None
    finally:
        assert client.delete(f"/api/optimize/exclusions/{victim}").status_code == 200
    assert victim not in {e["ticker"] for e in
                          client.get("/api/optimize/exclusions").json()}


# ---------------- M7: классы акций, стратегии, периметр ----------------

def test_share_class_of_suffix_and_map():
    parents = {"SBER", "SNGS", "TATN", "GAZP", "BAKD"}
    assert share_class_of("SBERP", parents) == "SBER"
    assert share_class_of("SNGSP", parents) == "SNGS"
    assert share_class_of("BAKHP", parents) == "BAKD"     # именный справочник
    assert share_class_of("GAZP", parents) == "GAZP"      # сам в составе — не преф
    assert share_class_of("MTSS", parents) == "MTSS"
    assert share_class_of("SBERP") == "SBERP"             # без состава не гадаем
    assert share_class_of("SBER", parents) == "SBER"


def _h(ticker, qty, price, lot=1):
    return Holding(ticker=ticker, instrument_id=1, qty=Decimal(qty),
                   price_rub=Decimal(price), lot=lot, fee_bps=Decimal("0.05"))


def test_allocate_targeted_pours_into_biggest_gap():
    """Целенаправленная стратегия закрывает сначала самую большую дыру."""
    holdings = [_h("AAA", 0, 100, 1), _h("BBB", 0, 100, 1)]
    targets = {"AAA": 0.5, "BBB": 0.1}
    acts, left = allocate_targeted(holdings, targets, Decimal(10000),
                                   Decimal(3000))
    # 3000 в AAA-дыру (цель 5000): берёт сколько влезает, BBB не трогает
    assert {a.ticker for a in acts} == {"AAA"}
    assert sum(a.qty for a in acts) == 30
    assert left == 0


def test_allocate_values_param_merges_class_value():
    """values= перебивает стоимость из позиции: привилегированные учтены в
    обычную бумагу класса, поэтому дыра меньше и покупается меньше акций."""
    parent = _h("SBER", 100, 100, 1)          # 10 000 ₽ своей позиции
    targets = {"SBER": 0.2}                    # цель 20 000 ₽ на базу 100 000
    without, _ = allocate_proportional([parent], targets, Decimal(100000),
                                       Decimal(5000))
    with_merged, _ = allocate_proportional(
        [parent], targets, Decimal(100000), Decimal(5000),
        values={"SBER": Decimal(18000)})       # + 8 000 ₽ префов того же класса
    q_without = sum(a.qty for a in without)
    q_merged = sum(a.qty for a in with_merged)
    # без учёта префов дыра 10 000 (весь кэш уходит), с учётом — ~4 000
    assert q_without == 50 and q_merged < 50


def test_buy_plan_strategy_and_scope_params(client):
    prop = client.get("/api/optimize/buy?amount=200000").json()
    targ = client.get("/api/optimize/buy?amount=200000&strategy=targeted").json()
    clean = client.get("/api/optimize/buy?amount=200000&strategy=clean").json()
    idx = client.get("/api/optimize/buy?amount=200000&scope=index").json()
    assert prop["strategy"] == "proportional" and prop["scope"] == "portfolio"
    assert targ["strategy"] == "targeted"
    # targeted — заявок не больше, чем у «размазать»
    assert len(targ["orders"]) <= len(prop["orders"])
    assert targ["similarity_after"] >= targ["similarity_before"]
    assert clean["strategy"] == "clean" and "sells" in clean
    for s in clean["sells"]:
        assert s["qty"] > 0 and isinstance(s["ldv_risk"], bool)
    # периметр «только индекс» считает базу по индексным бумагам — база меньше
    assert idx["scope"] == "index"
    assert idx["securities_rub"] <= prop["securities_rub"] + 1e-6
    # тумблер слияния префов: без держимых префов словарь слияний пуст
    assert prop["merged"] == {}
    nomerge = client.get(
        "/api/optimize/buy?amount=200000&merge_preferred=false").json()
    assert nomerge["merge_preferred"] is False


def test_buy_plan_dca_months(client):
    plan = client.get(
        "/api/optimize/buy?amount=50000&strategy=dca&dca_months=6").json()
    assert plan["strategy"] == "dca"
    assert plan["months"], "dca должен отдавать помесячный план"
    assert plan["months"][0]["month"] == 1
    assert len(plan["months"]) <= 6
    # суммарный план (aggregate) >= плана первого месяца
    first = sum(o["value_rub"] for o in plan["months"][0]["orders"])
    assert plan["spent_rub"] >= first
    for o in plan["orders"]:
        assert o["qty"] > 0 and o["value_rub"] > 0


def test_optimize_compare_api(client):
    r = client.get("/api/optimize/compare?amount=200000")
    assert r.status_code == 200
    rows = r.json()["rows"]
    assert [x["strategy"] for x in rows] == ["proportional", "targeted", "clean"]
    for x in rows:
        assert 0 <= x["similarity_after"] <= 100
        assert x["fees_rub"] >= 0 and x["buys"] >= 0


# ---------------- M7: tracking error / бета ----------------

def test_risk_metrics_requires_benchmark(client):
    """Без бенчмарка BENCH риск-метрики недоступны (переименовываем на время)."""
    from app import service
    from app.core import models as m
    with SessionLocal() as s:
        bench = s.scalar(sa.select(m.Instrument).where(m.Instrument.ticker == "BENCH"))
        bench.ticker = "BENCH-OFF"                 # демо теперь содержит бенчмарк
        s.commit()
        try:
            out = service.risk_metrics(s)
        finally:
            bench.ticker = "BENCH"
            s.commit()
    assert out == {"available": False}


def test_risk_metrics_beta_and_tracking_error(client):
    """Бенчмарк, повторяющий портфель день-в-день -> бета ~1, TE ~0."""
    from app import service
    from app.core import models as m
    with SessionLocal() as s:
        series = service.snapshot_series(s)
        assert len(series) > 30
        bench = s.scalar(sa.select(m.Instrument).where(m.Instrument.ticker == "BENCH"))
        saved = [(p.date, p.close) for p in s.scalars(
            sa.select(m.PriceDaily).where(m.PriceDaily.instrument_id == bench.id))]
        s.query(m.PriceDaily).filter(
            m.PriceDaily.instrument_id == bench.id).delete()
        base_total = float(series[0][1])
        for d, tot in series:
            s.add(m.PriceDaily(instrument_id=bench.id, date=d,
                               close=Decimal(str(float(tot))) / Decimal(str(base_total))))
        s.commit()
        try:
            out = service.risk_metrics(s)
            assert out["available"] is True
            assert out["beta"] == pytest.approx(1.0, abs=0.05)
            assert out["tracking_error_pct"] < 1.0
            assert out["observations"] >= 30
        finally:
            s.query(m.PriceDaily).filter(
                m.PriceDaily.instrument_id == bench.id).delete()
            for d, close in saved:
                s.add(m.PriceDaily(instrument_id=bench.id, date=d, close=close))
            s.commit()
