"""Telegram notifier via Bot API over httpx (no aiogram dependency).

Read-only notifications: ЛДВ, drift, декабрь, купоны. Set BOT_TOKEN and
BOT_CHAT_ID in .env, then `python -m app notify [--dry]`.
Later growth: aiogram bot with /portfolio command (M4).
"""
from __future__ import annotations

import datetime as dt

import httpx
import sqlalchemy as sa

from app.config import get_settings
from app.db import SessionLocal

API = "https://api.telegram.org/bot{token}/sendMessage"

KIND_NAMES = {
    "ldv": "ЛДВ скоро: лоту исполняется 3 года — продажа потеряет льготу",
    "coupon": "Предстоит купон",
    "dividend": "Дивидендная отсечка",
    "offer": "Оферта облигации",
    "december": "Декабрь: успейте зафиксировать убытки до конца года (T+1!)",
    "drift": "Дрейф портфеля от индекса выше порога",
    "rebalance": "Квартальная ребалансировка индекса",
}


def collect_messages(today: dt.date | None = None,
                     horizon_days: int = 14) -> list[str]:
    today = today or dt.date.today()
    out = []
    with SessionLocal() as s:
        from app.core import models as m
        for e in s.scalars(sa.select(m.Event).where(
                m.Event.kind != "ldv",
                m.Event.due_at >= today,
                m.Event.due_at <= today + dt.timedelta(days=horizon_days))):
            out.append(f"[{e.due_at}] {KIND_NAMES.get(e.kind, e.kind)} {e.payload_json}")
        # LDV: alert 30 days ahead of the date
        for e in s.scalars(sa.select(m.Event).where(
                m.Event.kind == "ldv",
                m.Event.due_at >= today,
                m.Event.due_at <= today + dt.timedelta(days=30))):
            out.append(f"[{e.due_at}] {KIND_NAMES['ldv']} {e.payload_json}")
    return out


def send(text: str) -> bool:
    st = get_settings()
    if not st.bot_token or not st.bot_chat_id:
        return False
    resp = httpx.post(API.format(token=st.bot_token),
                      json={"chat_id": st.bot_chat_id, "text": text,
                            "disable_web_page_preview": True},
                      timeout=15)
    return resp.status_code == 200


def notify(dry: bool = False) -> list[str]:
    msgs = collect_messages()
    if dry:
        return msgs
    for msg in msgs:
        send(msg)
    return msgs
