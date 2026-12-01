"""ИИ-пост-оптимизация: парсинг, валидация флагов, применение, эндпоинты.

Сеть не трогаем: chat() подменяем, ключ включаем monkeypatch-ом настроек
(иначе ai_status() вернёт «выключено» — режим опциональный)."""
import datetime as dt

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import ai
from app.api import router
from app.config import get_settings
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


# ---------------- статус: режим опциональный ----------------

def test_status_off_without_key(client):
    r = client.get("/api/ai/status")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is False          # ключ пуст -> выключено
    assert body["model"] is None
    assert body["reason"]


def test_status_on_with_key(monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_api_key", "sk-test")
    body = ai.ai_status()
    assert body["available"] is True
    assert body["model"]


def test_endpoint_409_when_disabled(client):
    r = client.post("/api/optimize/ai-review", json={"amount": 100000})
    assert r.status_code == 409


# ---------------- парсинг JSON из ответа модели ----------------

@pytest.mark.parametrize("text", [
    '{"verdict":"ok","flags":[]}',
    '```json\n{"verdict":"ok","flags":[]}\n```',
    'Вот результат:\n{"verdict":"ok","flags":[]}\nГотово.',
])
def test_parse_json_variants(text):
    assert ai.parse_model_json(text) == {"verdict": "ok", "flags": []}


def test_parse_json_garbage_raises():
    with pytest.raises(ai.AIError):
        ai.parse_model_json("я не умею в JSON")


# ---------------- валидация/нормализация флагов ----------------

PLAN = {"orders": [{"ticker": t} for t in ("SBER", "GAZP", "LKOH", "MTSS")]}


def test_normalize_drops_unknown_ticker():
    acc, rej = ai.normalize_flags(
        {"flags": [{"ticker": "AAPL", "action": "avoid_now", "reason": "нет в плане"}]},
        PLAN)
    assert acc == []
    assert rej and rej[0]["rejected"] == "тикера нет в плане"


def test_normalize_rejects_bad_action_and_empty_reason():
    flags = [{"ticker": "SBER", "action": "buy_more", "reason": "x"},
             {"ticker": "GAZP", "action": "avoid_now", "reason": "   "}]
    acc, rej = ai.normalize_flags({"flags": flags}, PLAN)
    assert acc == []
    assert {r["ticker"] for r in rej} == {"SBER", "GAZP"}


def test_normalize_defer_without_date_becomes_avoid():
    flags = [{"ticker": "SBER", "action": "defer", "reason": " гэп", "until": None}]
    acc, rej = ai.normalize_flags({"flags": flags}, PLAN)
    assert acc and acc[0]["action"] == "avoid_now" and acc[0]["until"] is None
    assert rej == []


def test_normalize_defer_past_date_rejected():
    flags = [{"ticker": "SBER", "action": "defer", "reason": "прошло",
              "until": "2020-01-01"}]
    acc, rej = ai.normalize_flags({"flags": flags}, PLAN)
    assert acc == [] and rej


def test_normalize_caps_at_max_flags():
    flags = [{"ticker": t, "action": "avoid_now", "reason": "r"}
             for t in ("SBER", "GAZP", "LKOH", "MTSS")]
    acc, rej = ai.normalize_flags({"flags": flags}, PLAN)
    assert len(acc) == ai.MAX_FLAGS
    assert len(rej) == 1
    assert "лимита" in rej[0]["rejected"]


def test_normalize_dedupes_same_ticker():
    flags = [{"ticker": "SBER", "action": "avoid_now", "reason": "1"},
             {"ticker": "SBER", "action": "defer", "reason": "2",
              "until": "2030-01-01"}]
    acc, _ = ai.normalize_flags({"flags": flags}, PLAN)
    assert [f["ticker"] for f in acc] == ["SBER"]
    assert acc[0]["action"] == "avoid_now"          # первое wins


# ---------------- применение: пересборка плана без имён ----------------

def test_review_rebuilds_plan_without_flagged(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_api_key", "sk-test")
    # узнаём, что вообще предлагает baseline-план на демо-данных
    baseline = client.get("/api/optimize/buy?amount=150000").json()
    tickers = [o["ticker"] for o in baseline["orders"]]
    assert tickers, "демо-план должен что-то покупать"
    drop = tickers[0]
    keep = tickers[1:]

    def fake_chat(prompt):
        return {"text": f'{{"verdict":"changed","flags":[{{"ticker":"{drop}",'
                        f'"action":"avoid_now","reason":"завтра дивидендный гэп",'
                        f'"confidence":"high","source":"календарь"}}],'
                        f'"notes":"одно имя под вопросом"}}', "usage": {}}
    monkeypatch.setattr(ai, "chat", fake_chat)

    r = client.post("/api/optimize/ai-review",
                    json={"amount": 150000, "today": None})
    assert r.status_code == 200
    body = r.json()
    assert body["verdict"] == "changed"
    assert [f["ticker"] for f in body["flags"]] == [drop]
    # применённый план не содержит отложенное имя и вообще не сломан
    imp = body["improved"]
    imp_tickers = [o["ticker"] for o in imp["orders"]]
    assert drop not in imp_tickers
    assert set(keep) >= set(imp_tickers)          # деньги переложились на остальных
    # сумма покупок + остаток = бюджет (деньги считает код, не модель)
    assert abs(imp["spent_rub"] + imp["leftover_cash_rub"] - 150000) < 1


def test_review_ok_when_model_happy(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_api_key", "sk-test")

    def fake_chat(prompt):
        return {"text": '{"verdict":"ok","flags":[],"notes":"план ровный",'
                        '"risks":["рынок волатилен"]}', "usage": {}}
    monkeypatch.setattr(ai, "chat", fake_chat)
    body = client.post("/api/optimize/ai-review",
                       json={"amount": 150000}).json()
    assert body["verdict"] == "ok"
    assert body["flags"] == []
    assert body["risks"] == ["рынок волатилен"]
    assert body["improved"]["similarity_after"] == body["baseline"]["similarity_after"]


def test_review_survives_bad_model_output(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_api_key", "sk-test")
    monkeypatch.setattr(ai, "chat", lambda p: {"text": "не JSON", "usage": {}})
    body = client.post("/api/optimize/ai-review", json={"amount": 150000}).json()
    assert body["available"] is True
    assert "не JSON" in body["error"]


def test_review_reports_ai_down(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_api_key", "sk-test")

    def boom(prompt):
        raise ai.AIError("ИИ недоступен: connect error")
    monkeypatch.setattr(ai, "chat", boom)
    body = client.post("/api/optimize/ai-review", json={"amount": 150000}).json()
    assert "недоступен" in body["error"]
