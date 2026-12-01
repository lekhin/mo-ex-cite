"""Каталог облигаций, пресеты стратегий и кризисный бэктест.

Сеть не трогаем: демо-сид создаёт каталог ОФЗ/корпоратов и 4 года цен."""
import datetime as dt
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import service
from app.api import router
from app.core import bonds as B
from app.core import models as m
from app.core import presets as P
from app.db import SessionLocal, init_db
from app.sync.demo import seed

TODAY = dt.date(2026, 11, 27)
D = Decimal


@pytest.fixture(scope="module")
def client():
    init_db()
    with SessionLocal() as s:
        seed(s, force=True, today=TODAY)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


# ---------------- рейтинги ----------------

@pytest.mark.parametrize("level,expected", [
    ("AAA", 22), ("AA+", 21), ("AA", 20), ("AA-", 19),
    ("A", 17), ("BBB+", 15), ("BBB", 14), ("BBB-", 13), ("BB+", 12),
    ("CCC", 5), ("D", 1), ("SD", 0),
])
def test_rating_rank_ladder(level, expected):
    assert B.rating_rank(level) == expected


def test_rating_rank_variants_and_unknown():
    assert B.rating_rank("AAA(RU)") == 22
    assert B.rating_rank("aa") == 20            # регистр не важен
    assert B.rating_rank("ААА") == 22            # кириллица
    assert B.rating_rank("мусор") is None
    assert B.rating_rank(None) is None


def test_is_investment_grade():
    assert B.is_investment_grade("BBB-") is True
    assert B.is_investment_grade("BB+") is False
    assert B.is_investment_grade(None) is False


def test_best_rating_picks_highest_freshest():
    ratings = [
        {"agencyName": "АКРА", "ratingLevel": "AA", "ratingDate": "2026-01-01T00:00:00Z"},
        {"agencyName": "АКРА", "ratingLevel": "AAA", "ratingDate": "2026-06-01T00:00:00Z"},
        {"agencyName": "Эксперт РА", "ratingLevel": "AA-", "ratingDate": "2026-05-01T00:00:00Z"},
    ]
    level, agency, d = B.best_rating(ratings)
    assert level == "AAA"                      # свежий AAA у АКРА
    assert agency == "АКРА"
    assert d == dt.date(2026, 6, 1)


def test_best_rating_empty():
    assert B.best_rating([]) == (None, None, None)


# ---------------- поиск по каталогу ----------------

@pytest.fixture()
def session(client):
    with SessionLocal() as s:
        yield s


def test_bond_search_ofz(client, session):
    r = service.bond_search(session, kind="ofz", sort="maturity")
    assert r["total"] >= 4
    assert all(x["kind"] == "ofz" for x in r["rows"])


def test_bond_search_min_rating(session):
    r = service.bond_search(session, min_rating="AAA")
    assert r["rows"], "демо-каталог содержит AAA-выпуски"
    assert all(x["rating"] == "AAA" for x in r["rows"])
    assert all(x["rating_agency"] for x in r["rows"])


def test_bond_search_replaced_flag(session):
    r = service.bond_search(session, kind="replaced")
    assert r["rows"] and all(x["replaced"] for x in r["rows"])


def test_bond_search_no_floating_and_horizon(session):
    r = service.bond_search(session, floating="no", perpetual="no",
                            max_maturity_years=3)
    assert r["rows"]
    for x in r["rows"]:
        assert x["floating"] is False and x["maturity"] is not None
        horizon = TODAY + dt.timedelta(days=3 * 365)
        assert x["maturity"] <= horizon.isoformat()


def test_bond_search_text_filter(session):
    r = service.bond_search(session, q="Газпром")
    assert r["rows"] and all("Газпром" in x["name"] for x in r["rows"])


def test_bonds_search_endpoint(client):
    r = client.get("/api/bonds/search?kind=ofz&limit=2")
    assert r.status_code == 200
    body = r.json()
    assert body["synced"] is True and len(body["rows"]) <= 2
    assert body["total"] >= len(body["rows"])


# ---------------- пресеты ----------------

def test_presets_list(client):
    rows = client.get("/api/optimize/presets").json()
    keys = {r["key"] for r in rows}
    assert "all_weather" in keys


def test_all_weather_classes_sum_to_one():
    p = P.PRESETS["all_weather"]
    assert abs(sum(c.weight for c in p.classes) - 1.0) < 1e-9


def test_preset_wanted_instruments(session):
    wanted = P.wanted_instruments(session, "all_weather")
    tickers = [t for t, _ in wanted]
    assert "GOLD" not in tickers              # докупка — GLDRUB_TOM, GOLD — прокси
    assert any(t.startswith("2624") for t in tickers)     # ОФЗ из каталога
    assert len(wanted) >= 5


def test_preset_buy_plan_class_aware(session):
    """Держимые акции зачитываются в класс «Акции»: при перевесе акций класс
    не получает денег, а ОФЗ/золото — получают."""
    plan = service.preset_buy_plan(session, "all_weather", amount_rub=300_000,
                                   today=TODAY)
    assert plan["preset"]["key"] == "all_weather"
    classes = {c["label"]: c for c in plan["classes"]}
    assert classes["Акции"]["current_pct"] > 30.0
    assert classes["Акции"]["budget_rub"] == 0
    assert classes["Длинные ОФЗ"]["budget_rub"] > 0
    tick = {o["ticker"] for o in plan["orders"]}
    assert not (tick & {"SBER", "GAZP", "LKOH"})       # акции не докупаем
    assert plan["spent_rub"] + plan["leftover_cash_rub"] == pytest.approx(
        300_000, abs=1.0)


def test_preset_unknown(session):
    r = service.preset_buy_plan(session, "nope")
    assert "unknown preset" in r["error"]


def test_buy_endpoint_preset(client):
    r = client.get("/api/optimize/buy?preset=all_weather&amount=100000")
    body = r.json()
    assert r.status_code == 200
    assert body["preset"]["key"] == "all_weather"
    assert body["base_rub"] > 0


# ---------------- кризисный бэктест ----------------

def test_backtest_available_and_math(client):
    r = client.get("/api/analytics/backtest?date=2024-01-15&preset=all_weather")
    b = r.json()
    assert b["available"] is True
    assert b["capital_then_rub"] > 0 and b["actual_now_rub"] > 0
    assert b["whatif_weight_pct"] == pytest.approx(100.0, abs=1.0)
    assert b["series"] and b["series"][0]["date"] == "2024-01-15"
    assert b["series"][-1]["date"] >= TODAY.isoformat()
    # просадки — неположительны
    assert b["actual_max_drawdown_pct"] <= 0
    assert b["whatif_max_drawdown_pct"] <= 0


def test_backtest_index_mode(client):
    b = client.get("/api/analytics/backtest?date=2024-01-15&preset=__index").json()
    assert b["available"] is True
    assert b["title"].startswith("IMOEX")


def test_backtest_no_history(session):
    b = service.crisis_backtest(session, date=dt.date(2015, 8, 24))
    assert b["available"] is False
    assert "backfill" in b["reason"]


def test_backtest_unknown_preset(session):
    b = service.crisis_backtest(session, date=dt.date(2024, 1, 15), preset="nope")
    assert b["available"] is False


def test_split_adjustment():
    """Дробление 1:10 (OBLG 1000→100) не должно выглядеть обвалом −90%."""
    pts = [(dt.date(2019, 1, 1), D("1000")), (dt.date(2021, 4, 12), D("1210")),
           (dt.date(2021, 4, 13), D("121")), (dt.date(2026, 1, 1), D("215"))]
    out = service._adjust_splits(pts)
    assert [float(p[1]) for p in out] == pytest.approx(
        [100.0, 121.0, 121.0, 215.0], rel=1e-6)
    # обычные кризисные просадки (≤30%) не трогаем
    crash = [(dt.date(2022, 2, 23), D("100")), (dt.date(2022, 2, 24), D("70"))]
    assert service._adjust_splits(crash) == crash


def test_position_cost_after_stock_split(session):
    """Дробление акции 1:10 (кейс T-Технологий): FIFO-лоты предсплитовые
    (2 шт. по ~3150 ₽), снапшот брокера — послесплитовое количество
    (20 шт. по 285 ₽). Без поправки себестоимость раздувается в 10 раз
    и бумажный П&Л показывает −91% (ровно те «−1,29 млн ₽», что рисует
    приложение брокера). С поправкой: −9,5%."""
    inst = m.Instrument(figi="SPLT-DEMO", ticker="SPLT-DEMO", kind="share",
                        currency="RUB", lot=1, name="Дробление demo")
    session.add(inst)
    session.flush()
    d0, d1 = dt.datetime(2025, 11, 3, 10), dt.datetime(2025, 12, 1, 10)
    for ts, qty, px in ((d0, 1, D("3150")), (d1, 1, D("3200"))):
        op = m.Operation(account_id=1, instrument_id=inst.id, kind="buy",
                         traded_at=ts, qty=D(qty), price=D(px),
                         payment=-D(px) * qty, dedupe_hash=f"splt{ts}")
        session.add(op)
        session.flush()
        session.add(m.TaxLot(account_id=1, instrument_id=inst.id,
                             buy_op_id=op.id, opened_at=ts, qty_open=D(qty),
                             qty_left=D(qty), unit_cost=D(px)))
    for d, close in ((dt.date(2025, 11, 3), D("316")),
                     (dt.date(2025, 12, 1), D("320")),
                     (TODAY, D("285"))):
        session.add(m.PriceDaily(instrument_id=inst.id, date=d, close=close))
    snap = m.Snapshot(account_id=1, date=TODAY)
    session.add(snap)
    session.flush()
    session.add(m.PositionSnapshot(
        snapshot_id=snap.id, instrument_id=inst.id, qty=D(20), price=D("285"),
        value_rub=D("5700")))
    session.commit()
    try:
        assert service.split_factor(session, inst.id) == 10
        row = next(p for p in service.positions(session)
                   if p["ticker"] == "SPLT-DEMO")
        assert row["qty"] == 20.0
        assert row["cost_rub"] == pytest.approx(6350.0)      # сумма не меняется
        assert row["unrealized_rub"] == pytest.approx(-650.0)  # −10%, не −91%
    finally:
        session.query(m.PositionSnapshot).filter_by(
            instrument_id=inst.id).delete()
        session.query(m.Snapshot).filter_by(id=snap.id).delete()
        session.query(m.TaxLot).filter_by(instrument_id=inst.id).delete()
        session.query(m.Operation).filter_by(instrument_id=inst.id).delete()
        session.query(m.PriceDaily).filter_by(instrument_id=inst.id).delete()
        session.query(m.Instrument).filter_by(id=inst.id).delete()
        session.commit()


# ---------------- валютный П&Л ----------------

def test_currency_cost_proportional_to_snapshot_qty(client):
    """Себестоимость валюты нормируется на количество из снапшота: раньше
    «4 юаня» оценивались себестоимостью 28 000 юаней (−349к ₽ П&Л)."""
    ov = client.get("/api/portfolio/overview").json()
    for p in ov["positions"]:
        if (p["ticker"] or "").endswith("RUB_TOM"):
            assert abs(p["unrealized_rub"]) < p["value_rub"] + 1000


def test_bond_search_empty_catalog_hint(client):
    """Пустой справочник — понятная подсказка, а не пустая таблица."""
    with SessionLocal() as s:
        s.execute(m.BondCatalog.__table__.delete())
        s.commit()
        r = service.bond_search(s)
    assert r["rows"] == [] and r["synced"] is False
    assert "sync-bonds" in r["error"]
    with SessionLocal() as s:          # вернуть демо-каталог для других тестов
        seed(s, force=True, today=TODAY)
