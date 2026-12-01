"""ИИ-пост-оптимизация плана докупок (опциональный режим).

Идея из обсуждения: алгоритм считает план (baseline), модель его не
пересчитывает, а валидирует — ищет причины НЕ покупать что-то прямо сейчас
(дивидендный гэп завтра, SPO, делистинг, свежий негатив) и предлагает
адресные отклонения с обоснованием, уверенностью и источником. Деньги, лоты
и веса пересчитывает детерминированный код: флаг `avoid_now`/`defer` просто
исключает тикер, и `buy_plan` перекладывает деньги на остальные имена.

Без AI_API_KEY в .env режим выключен — проект работает без ИИ.

Веб-поиска у локальной модели нет; «свежие факты» ей даёт наш собственный
календарь (официальные дивиденды/купон/оферты из T-API и MOEX) — они
помечены источником и датой. Факты из знаний модели помечаются
«знания модели» с датой актуальности — их надо перепроверить.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app import service
from app.config import get_settings

log = logging.getLogger(__name__)

# не более N отклонений за разбор — иначе модель «оптимизирует» вопреки цели
MAX_FLAGS = 3
ACTIONS = ("avoid_now", "defer")

SYSTEM_PROMPT = """Ты — аналитик портфельных инвестиций на MOEX (брокер Т-Инвестиции).
Задача — ПРОВЕРИТЬ готовый алгоритмический план докупок под веса индекса IMOEX
и предложить минимальные адресные отклонения. Ты не пересчитываешь деньги,
лоты и веса — это делает код. Ты ищешь только причины отложить покупку.

Жёсткие правила:
1. План — baseline. Отклонение только при конкретном факте. Нет факта — нет флага.
2. Не выдумывай числа, даты, новости. Если это факт из твоего обучения (не из
   переданного календаря) — помечай источник «знания модели» и дату as_of,
   уверенность не выше medium.
3. Факты из «Календаря событий» переданы из официальных данных (T-API/MOEX) —
   им доверяй, источник «календарь», дата точная.
4. Разрешённые флаги: action avoid_now (не покупать вообще в этом плане) или
   defer (не покупать до даты until, позже — ок). Максимум 3 флага. Флаг
   только для тикера из плана.
5. Не превращай план в активный отбор: цель — следование индексу. Не советуй
   новые бумаги и продажи.
6. Не давай индивидуальных инвестрекомендаций: формулируй как риск/гипотезу.
7. Пиши по-русски, кратко.

Ответ — строго один JSON без пояснений вне него:
{
 "verdict": "ok" или "changed",
 "flags": [{"ticker": "...", "action": "avoid_now|defer", "until": "ГГГГ-ММ-ДД или null",
            "reason": "1-2 предложения с фактом", "confidence": "high|medium|low",
            "source": "календарь|знания модели|URL", "as_of": "ГГГГ-ММ-ДД или null"}],
 "facts": [{"ticker": "...", "fact": "1 предложение", "source": "...", "as_of": "..."}],
 "risks": ["..."],
 "notes": "общая оценка плана 1-3 предложения"
}
Если план в порядке — verdict "ok", пустой flags. Не меняй план ради изменения.
facts — самое важное, не больше 5, каждое в одну строку (140 символов)."""


class AIError(RuntimeError):
    pass


def ai_status() -> dict[str, Any]:
    st = get_settings()
    ok = bool(st.ai_api_key.strip() and st.ai_base_url.strip() and st.ai_model.strip())
    reason = None
    if not ok:
        reason = ("AI_API_KEY не задан в .env — ИИ-разбор отключён; "
                  "приложение работает без него")
    return {"available": ok, "model": st.ai_model if ok else None,
            "reason": reason}


# ---------------- prompt ----------------

def build_user_prompt(plan: dict, events: list[dict], portfolio: dict,
                      today: dt.date) -> str:
    orders = [{
        "ticker": o["ticker"], "sum_rub": round(o["value_rub"]),
        "weight_now": round(o["weight_before"] * 100, 2),
        "weight_after": round(o["weight_after"] * 100, 2),
        "weight_target": round(o["weight_target"] * 100, 2),
    } for o in plan["orders"]]
    ev = [{
        "ticker": e.get("ticker"), "kind": e["kind"],
        "date": e.get("due_at"), "text": e["text"],
    } for e in events]
    top = [{
        "ticker": p.get("ticker") or p["figi"],
        "weight_pct": round(p["value_rub"] / portfolio["total_rub"] * 100, 1)
        if portfolio.get("total_rub") else None,
        "unrealized_rub": round(p["unrealized_rub"]),
    } for p in sorted(portfolio["positions"],
                      key=lambda p: -p["value_rub"])[:12]]
    parts = [
        f"Сегодня {today.isoformat()}.",
        f"Портфель: {round(portfolio['total_rub']):,} ₽, свободный кэш "
        f"{round(portfolio['cash_rub']):,} ₽. Топ-12 позиций: "
        + json.dumps(top, ensure_ascii=False),
        f"План докупок (стратегия {plan.get('strategy')}, периметр "
        f"{plan.get('scope')}, пополнение {round(plan['amount_rub']):,} ₽): "
        + json.dumps(orders, ensure_ascii=False),
        "Календарь событий (официальные данные T-API/MOEX, даты точные): "
        + json.dumps(ev, ensure_ascii=False),
        "Проверь план и верни JSON по форме из системного сообщения.",
    ]
    return "\n\n".join(parts)


# ---------------- model call ----------------

def chat(prompt: str) -> dict[str, Any]:
    """Один запрос к OpenAI-совместимому /chat/completions, JSON-ответ."""
    st = get_settings()
    if not (st.ai_api_key.strip() and st.ai_base_url.strip()):
        raise AIError("ИИ не настроен (AI_API_KEY/AI_BASE_URL)")
    url = st.ai_base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": st.ai_model,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                     {"role": "user", "content": prompt}],
        "temperature": 0.2,          # стабильность важнее креатива
        "max_tokens": 4000,
    }
    headers = {"Authorization": f"Bearer {st.ai_api_key}"}
    last_err: Exception | None = None
    # сначала с response_format=json_object (vLLM guided decoding доводит JSON
    # до валидного), при 400 — обычным запросом; в любом ответе потом парсим
    for payload in ({**body, "response_format": {"type": "json_object"}}, body):
        try:
            with httpx.Client(timeout=st.ai_timeout) as c:
                r = c.post(url, json=payload, headers=headers)
            if r.status_code == 400 and "response_format" in payload:
                continue             # сервер не знает json_mode — пробуем без
            r.raise_for_status()
            data = r.json()
            msg = data["choices"][0]["message"]
            # reasoning-модели (Qwen) могут положить текст в `reasoning`
            text = (msg.get("content") or msg.get("reasoning") or "")
            return {"text": text, "usage": data.get("usage") or {}}
        except (httpx.HTTPError, KeyError, IndexError) as e:
            last_err = e
    raise AIError(f"ИИ недоступен: {last_err}")


def parse_model_json(text: str) -> dict:
    """Достаёт JSON из ответа: прямо, из ```-блока или как первый {...}."""
    text = text.strip()
    attempts = [text]
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        attempts.append(fence.group(1))
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        attempts.append(text[start:end + 1])
    for a in attempts:
        try:
            obj = json.loads(a)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    raise AIError("модель вернула не JSON")


# ---------------- deterministic apply ----------------

def normalize_flags(obj: dict, plan: dict) -> tuple[list[dict], list[dict]]:
    """Фильтрует флаги модели: только тикеры из плана, только допустимые
    действия, не больше MAX_FLAGS. Возвращает (принятые, отклонённые)."""
    plan_tickers = {o["ticker"] for o in plan["orders"]}
    accepted: list[dict] = []
    rejected: list[dict] = []
    seen: set[str] = set()
    for f in obj.get("flags") or []:
        if not isinstance(f, dict):
            continue
        t = str(f.get("ticker") or "").upper().strip()
        action = str(f.get("action") or "").strip()
        reason = str(f.get("reason") or "").strip()
        if t in seen:
            continue
        if t not in plan_tickers:
            rejected.append({**f, "ticker": t,
                             "rejected": "тикера нет в плане"})
            continue
        if action not in ACTIONS:
            rejected.append({**f, "ticker": t,
                             "rejected": f"действие не {ACTIONS}"})
            continue
        if not reason:
            rejected.append({**f, "ticker": t, "rejected": "пустое обоснование"})
            continue
        if action == "defer" and not f.get("until"):
            action = "avoid_now"     # defer без даты = не покупать сейчас
        until = None
        if action == "defer":
            try:
                until = dt.date.fromisoformat(str(f["until"])[:10])
            except ValueError:
                rejected.append({**f, "ticker": t, "rejected": "некорректная until"})
                continue
            if until <= dt.date.today():
                rejected.append({**f, "ticker": t,
                                 "rejected": "дата defer уже прошла"})
                continue
        if len(accepted) >= MAX_FLAGS:
            rejected.append({**f, "ticker": t,
                             "rejected": f"свыше лимита {MAX_FLAGS} флагов"})
            continue
        seen.add(t)
        accepted.append({
            "ticker": t, "action": action, "until": until.isoformat() if until else None,
            "reason": reason,
            "confidence": str(f.get("confidence") or "").lower() or None,
            "source": str(f.get("source") or "знания модели"),
            "as_of": str(f["as_of"])[:10] if f.get("as_of") else None,
        })
    return accepted, rejected


def _plan_summary(plan: dict) -> dict:
    return {
        "amount_rub": plan["amount_rub"], "spent_rub": plan["spent_rub"],
        "leftover_cash_rub": plan["leftover_cash_rub"],
        "similarity_after": plan["similarity_after"],
        "coverage_after": plan["coverage_after"],
    }


def _log_review(record: dict) -> None:
    """Журнал разборов: data/ai_reviews.jsonl (промпт, ответ, что применили)."""
    try:
        st = get_settings()
        p = st.db_path.parent / "ai_reviews.jsonl"
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        log.warning("не удалось записать журнал ИИ-разборов", exc_info=True)


def review_buy_plan(session: Session, *, amount_rub: float | None = None,
                    account_id: int | None = None,
                    min_weight_pct: float | None = None,
                    strategy: str = "proportional",
                    scope: str = "portfolio",
                    merge_preferred: bool | None = None,
                    dca_months: int = 12,
                    today: dt.date | None = None) -> dict[str, Any]:
    """Алгоритмический baseline -> ИИ-флаги -> детерминированный улучшенный план."""
    today = today or dt.date.today()
    st = get_settings()
    kw = {"amount_rub": amount_rub, "account_id": account_id,
          "min_weight_pct": min_weight_pct, "strategy": strategy, "scope": scope,
          "merge_preferred": merge_preferred, "dca_months": dca_months,
          "today": today}
    baseline = service.buy_plan(session, **kw)
    if baseline.get("error"):
        return {"available": True, "error": baseline["error"],
                "model": st.ai_model}

    ov = service.overview(session, today, account_id)
    cal = service.calendar(session, today)
    plan_tickers = {o["ticker"] for o in baseline["orders"]}
    horizon = today + dt.timedelta(days=60)
    events = [e for e in cal["events"]
              if e.get("ticker") in plan_tickers and e.get("due_at")
              and e["due_at"] <= horizon.isoformat()]

    prompt = build_user_prompt(baseline, events, ov, today)
    t0 = time.monotonic()
    try:
        raw = chat(prompt)
    except AIError as e:
        return {"available": True, "error": str(e), "model": st.ai_model}
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    try:
        obj = parse_model_json(raw["text"])
    except AIError as e:
        _log_review({"ts": dt.datetime.now(dt.UTC).isoformat(), "model": st.ai_model,
                     "prompt": prompt, "response": raw["text"], "error": str(e)})
        return {"available": True, "error": str(e), "model": st.ai_model,
                "elapsed_ms": elapsed_ms, "raw": raw["text"][:2000]}

    accepted, rejected = normalize_flags(obj, baseline)

    # применяем детерминированно: исключённые имена пересобирают план
    if accepted:
        extra = {f["ticker"] for f in accepted}
        improved = service.buy_plan(session, extra_excluded=extra, **kw)
        improved_flags = [f for f in accepted if f["ticker"] in extra]
    else:
        improved, improved_flags = dict(baseline), []

    record = {
        "ts": dt.datetime.now(dt.UTC).isoformat(), "model": st.ai_model,
        "params": {k: (str(v) if isinstance(v, dt.date) else v)
                   for k, v in kw.items()},
        "prompt": prompt, "response": raw["text"],
        "flags": accepted, "rejected": rejected, "elapsed_ms": elapsed_ms,
    }
    _log_review(record)
    return {
        "available": True, "model": st.ai_model, "elapsed_ms": elapsed_ms,
        "usage": raw.get("usage") or {},
        "verdict": str(obj.get("verdict") or ("changed" if accepted else "ok")),
        "notes": str(obj.get("notes") or ""),
        "flags": improved_flags, "rejected_flags": rejected,
        "facts": [f for f in (obj.get("facts") or []) if isinstance(f, dict)],
        "risks": [str(r) for r in (obj.get("risks") or [])],
        "calendar_used": events,
        "baseline": _plan_summary(baseline),
        "improved": improved,
    }
