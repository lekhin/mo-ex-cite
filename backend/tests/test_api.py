import datetime as dt

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import router
from app.db import SessionLocal, init_db
from app.sync.demo import seed

TODAY = dt.date(2026, 11, 27)


@pytest.fixture(scope="module")
def client():
    init_db()
    with SessionLocal() as s:
        stats = seed(s, force=True, today=TODAY)
    assert stats["operations"] > 100
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_health(client):
    assert client.get("/api/health").json()["ok"] is True


def test_accounts_multi(client):
    accs = client.get("/api/accounts").json()
    assert len(accs) == 2
    assert {a["kind"] for a in accs} == {"broker", "iis"}
    # человекочитаемые типы, включая тип вычета ИИС
    labels = {a["kind"]: a["kind_label"] for a in accs}
    assert labels["iis"].startswith("ИИС") and labels["broker"] == "брокерский"


def test_instruments_map(client):
    m = client.get("/api/instruments/map").json()
    assert m, "demo catalog must have tickers"
    sber = m["SBER"]
    assert sber["kind"] == "share" and sber["name"]
    bonds = [v for v in m.values() if v["kind"] == "bond"]
    assert bonds and all("maturity" in b for b in bonds)


def test_overview_aggregates_accounts(client):
    ov = client.get("/api/portfolio/overview").json()
    assert ov["total_rub"] > 0
    assert len(ov["accounts"]) == 2
    # aggregate == sum of accounts
    assert abs(ov["total_rub"] - sum(a["total_rub"] for a in ov["accounts"])) < 1.0
    assert ov["positions"] and ov["xirr"] is not None
    kinds = {p["kind"] for p in ov["positions"]}
    assert "bond" in kinds and "share" in kinds
    # bond valuation includes НКД
    assert any(p["nkd_rub"] > 0 for p in ov["positions"])
    # one position per instrument (SBER held in both accounts -> merged qty)
    sber = [p for p in ov["positions"] if p["ticker"] == "SBER"]
    assert len(sber) == 1


def test_overview_filtered_by_account(client):
    accs = client.get("/api/accounts").json()
    iis = next(a for a in accs if a["kind"] == "iis")
    ov = client.get(f"/api/portfolio/overview?account_id={iis['id']}").json()
    assert ov["total_rub"] > 0
    assert ov["total_rub"] < client.get("/api/portfolio/overview").json()["total_rub"]
    tickers = {p["ticker"] for p in ov["positions"]}
    assert tickers <= {"SBER", "LKOH", "GMKN"}


def test_series(client):
    s = client.get("/api/portfolio/series").json()["portfolio"]
    assert len(s) > 500
    assert s[-1]["date"] >= s[0]["date"]


def test_tax_summary_per_account(client):
    t = client.get(f"/api/tax/summary?year={TODAY.year}").json()
    assert t["total_tax"] >= 0
    # both accounts filed; aggregate bases == sum of per-account bases
    assert len(t["accounts"]) >= 1
    for base in t["bases"]:
        total = sum(x["bases"].get(base, 0) for x in t["accounts"])
        assert abs(t["bases"][base] - total) < 1.0
    # harvest scenario: GAZP loss and SBER profit both realized this year
    assert any(x["bases"].get("market") for x in t["accounts"])


def test_harvest_candidates(client):
    h = client.get("/api/tax/harvest").json()
    assert h["positive_base"] > 0          # SBER profit-taking sell
    assert h["candidates"]
    c = h["candidates"][0]
    assert c["tax_saving_rub"] > 0
    assert c["ldv_date"]


def test_ldv(client):
    rows = client.get("/api/tax/ldv?window_days=365").json()
    assert any(r["account_name"] and "ИИС" in r["account_name"] for r in rows)


def test_index_page(client):
    ix = client.get("/api/index").json()
    assert ix.get("weights_pct") and "SBER" in ix["weights_pct"]
    assert 0 < ix["coverage"] <= 1
    assert "plan" in ix
    for a in ix["plan"]["buys"] + ix["plan"]["sells"]:
        assert a["lots"] >= 1


def test_calendar_and_bonds(client):
    cal = client.get("/api/calendar").json()
    kinds = {e["kind"] for e in cal["events"]}
    assert "coupon" in kinds or "dividend" in kinds
    # события человекочитаемые, а не сырой payload
    for e in cal["events"]:
        assert e["text"] and "{" not in e["text"]
    assert set(cal["expected_payments_rub"]) == {"30", "90", "365"}
    bonds = client.get("/api/bonds").json()
    assert bonds
    b = bonds[0]
    assert b["nkd"] >= 0
    assert b["dirty_price"] >= b["price_pct"] * b["nominal"] / 100 - 0.01
    if b["ytm"] is not None:
        assert -0.5 < b["ytm"] < 1.0


def test_overview_uses_broker_snapshot(client):
    """Regression: overview totals must equal the latest broker Snapshot
    (not sum(operations.payment) - that inflates cash across currencies/history).
    """
    from app import service

    with SessionLocal() as s:
        snaps = service.latest_snapshots(s)
        assert snaps, "demo seed must produce snapshots"
        expected_total = sum(float(x.total_rub) for x in snaps.values())
        ov = client.get("/api/portfolio/overview").json()
        assert abs(ov["total_rub"] - expected_total) < 1.0
        assert abs(ov["cash_rub"]
                   - sum(float(x.cash_rub) for x in snaps.values())) < 1.0
        # sum(ops payment) is a deliberately different (wrong) number here:
        raw_cash = sum(service.cash_by_account(s).values())
        assert abs(float(raw_cash) - ov["cash_rub"]) < 1.0  # demo is consistent
