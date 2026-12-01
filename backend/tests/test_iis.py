"""M8.15: страница ИИС (вычет А, срок, предупреждения) и лимиты вывода."""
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
        seed(s, force=True, today=TODAY)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_iis_page(client):
    r = client.get("/api/iis")
    assert r.status_code == 200
    body = r.json()
    acc = next(a for a in body["accounts"] if a["name"].startswith("Демо-ИИС"))
    assert acc["deduction_type"] in ("A", "B")
    assert acc["opened_at"]                      # первое пополнение задано
    # демо: счёт открыт в 2022 (сегодня 2026-11-27 минус 4 года истории) → 3 года
    assert acc["min_term_years"] == 3
    assert acc["term_end"] and acc["days_left"] == 0   # срок выдержан
    assert any("выдержан" in w for w in acc["warnings"])
    # вычет типа А: 13% от пополнений, но не больше 400 000 ₽ базы в год
    for y in acc["yearly"]:
        assert y["deductible_rub"] <= 400_000
        assert y["deductible_rub"] == min(y["contributed_rub"], 400_000)
        if acc["deduction_type"] == "A":
            assert y["refund_rub"] == pytest.approx(y["deductible_rub"] * 0.13,
                                                    abs=1)
    total = sum(y["contributed_rub"] for y in acc["yearly"])
    assert acc["total_contributed_rub"] == pytest.approx(total, abs=1)
    assert "note" in body


def test_withdraw_limits_snapshot(client):
    """Без токена REST-ручка не падает: считает доступное из кассы снапшота."""

    class NoToken:
        readonly_token = ""
    monkey = _monkeypatch_settings(NoToken())
    try:
        r = client.get("/api/withdraw-limits?refresh=1")
    finally:
        monkey()
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["source"] == "snapshot"
    assert body["accounts"]
    for a in body["accounts"]:
        assert isinstance(a["withdrawable_rub"], (int, float))


def _monkeypatch_settings(obj):
    import app.config as cfg
    old = cfg.get_settings
    cfg.get_settings = lambda: obj
    return lambda: setattr(cfg, "get_settings", old)
