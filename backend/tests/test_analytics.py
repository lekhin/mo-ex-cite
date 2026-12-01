"""M8: полезность сделок, риск-паспорт, стресс-тесты."""
import datetime as dt

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import service
from app.api import router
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


# ---------------- /api/analytics/trades ----------------

def test_trades_totals_match_fifo(client):
    """Суммы полезности сходятся с FIFO-матчами."""
    import sqlalchemy as sa

    from app.core import models as m
    r = client.get("/api/analytics/trades")
    assert r.status_code == 200
    body = r.json()
    rows, summary = body["rows"], body["summary"]
    assert rows, "на демо-данных должны быть закрытые сделки"
    with SessionLocal() as s:
        realized = s.scalar(sa.select(sa.func.sum(m.FifoMatch.pnl))
                            .where(m.FifoMatch.base_kind == "market"))
    assert summary["realized_rub"] == pytest.approx(float(realized), abs=1)
    # вклад = реализованное + доходы − налог + нереализованное (по строкам)
    for row in rows:
        parts = (row["realized_rub"] + row["income_rub"] - row["est_tax_rub"]
                 + row["unrealized_rub"])
        assert row["total_earned_rub"] == pytest.approx(parts, abs=1)
        assert row["status"] == (
            "useful" if row["total_earned_rub"] >= 0 else "harmful")
    # строки отсортированы: полезные сверху, вредные снизу
    assert rows[0]["total_earned_rub"] >= rows[-1]["total_earned_rub"]
    assert summary["best"] == rows[0]["ticker"]
    assert summary["worst"] == rows[-1]["ticker"]


def test_trades_xirr_and_tax_estimate(client):
    rows = client.get("/api/analytics/trades").json()["rows"]
    sber = next(r for r in rows if r["ticker"] == "SBER")
    # демо закладывает прибыльную продажу SBER в этом году
    assert sber["realized_rub"] > 0
    assert sber["est_tax_rub"] >= 0
    if sber["xirr_pct"] is not None:
        assert -100 <= sber["xirr_pct"] < 100000
    # убыточные лоты не создают налога на свою часть
    for r in rows:
        if r["realized_rub"] < 0:
            assert r["est_tax_rub"] == 0


def test_trades_account_filter(client):
    all_rows = client.get("/api/analytics/trades").json()["rows"]
    acc = all_rows[0]["account_id"]
    part = client.get(f"/api/analytics/trades?account_id={acc}").json()["rows"]
    assert part and len(part) <= len(all_rows)
    assert {r["account_id"] for r in part} == {acc}


# ---------------- /api/analytics/risk ----------------

def test_risk_passport_demo(client):
    r = client.get("/api/analytics/risk")
    assert r.status_code == 200
    body = r.json()
    ser = body["series"]
    assert ser["available"] is True          # демо сеит дневные снапшоты
    assert ser["volatility_pct"] > 0
    assert 0 <= ser["max_drawdown_pct"] < 100
    assert body["cash_rub"] >= 0
    assert 0 < body["cash_pct"] < 100
    assert sum(body["classes"].values()) > 0
    assert body["top10"] and body["top10"][0]["weight_pct"] >= \
        body["top10"][-1]["weight_pct"]
    assert body["hhi_pct"] > 0


def test_risk_passport_degrades_without_series(client):
    """На счёте без снапшотов ряд метрик недоступен, структура — считается."""
    from app.core import models as m
    from app.sync.jobs import ensure_user
    with SessionLocal() as s:
        user = ensure_user(s)
        acc = m.Account(user_id=user.id, ext_id="EMPTY-1", kind="broker",
                        name="Пустой")
        s.add(acc)
        s.commit()
        acc_id = acc.id
    try:
        with SessionLocal() as s:
            out = service.risk_passport(s, account_id=acc_id)
        assert out["series"] == {"available": False}
        assert out["classes"] == {}
    finally:
        with SessionLocal() as s:
            s.query(m.Account).filter(m.Account.id == acc_id).delete()
            s.commit()


# ---------------- /api/analytics/stress ----------------

def test_stress_presets(client):
    r = client.get("/api/analytics/stress")
    assert r.status_code == 200
    rows = r.json()["rows"]
    assert [x["date"] for x in rows] == ["2015-08-24", "2020-10-19",
                                         "2022-02-25"]
    # история демо короче пресетов — ранние даты честно недоступны
    for x in rows:
        assert x["available"] in (True, False)
        if not x["available"]:
            assert "backfill" in x["reason"]


def test_stress_with_custom_date(client):
    """Дата внутри истории цен: позиции переоцениваются по ценам того дня."""
    import sqlalchemy as sa

    from app.core import models as m
    with SessionLocal() as s:
        d0 = s.scalar(sa.select(sa.func.min(m.PriceDaily.date)))
        dmid = d0 + dt.timedelta(days=120)
        dmid = s.scalar(sa.select(sa.func.min(m.PriceDaily.date))
                        .where(m.PriceDaily.date >= dmid))
    with SessionLocal() as s:
        body = service.stress_tests(s, dates=[dmid])
    row = next(x for x in body["rows"] if x["date"] == dmid.isoformat())
    assert row["available"] is True
    assert row["coverage_pct"] > 0
    assert row["value_now_rub"] > 0
    assert row["value_then_rub"] > 0
    assert isinstance(row["change_pct"], float)
    # чем хуже рынок был в тот день, тем сильнее просела бы стоимость
