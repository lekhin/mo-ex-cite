"""FastAPI read-only API."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import service
from app.db import SessionLocal

router = APIRouter(prefix="/api")


class ExclusionIn(BaseModel):
    ticker: str
    note: str | None = None


class AiReviewIn(BaseModel):
    amount: float | None = None
    account_id: int | None = None
    min_weight: float | None = Field(default=None, ge=0, le=100)
    strategy: str = Field(default="proportional",
                          pattern="^(proportional|targeted|clean|dca)$")
    scope: str = Field(default="portfolio", pattern="^(portfolio|index)$")
    merge_preferred: bool | None = None
    dca_months: int = 12


def get_session():
    with SessionLocal() as session:
        yield session


@router.get("/health")
def health():
    return {"ok": True, "time": dt.datetime.now(dt.UTC).isoformat()}


@router.get("/accounts")
def accounts(session: Session = Depends(get_session)):
    return [{"id": a.id, "ext_id": a.ext_id, "name": a.name, "kind": a.kind,
             "kind_label": service.account_label(a.kind), "status": a.status}
            for a in service.accounts_list(session)]


@router.get("/instruments/map")
def instruments_map(session: Session = Depends(get_session)):
    """ticker -> карточка бумаги (имя, тип, сектор, ISIN, погашение/оферта) —
    для всплывающих подсказок во всех таблицах."""
    return service.instrument_map(session)


@router.get("/portfolio/overview")
def portfolio_overview(account_id: int | None = None,
                       session: Session = Depends(get_session)):
    return service.overview(session, account_id=account_id)


@router.get("/portfolio/series")
def portfolio_series(with_benchmark: bool = False, account_id: int | None = None,
                     session: Session = Depends(get_session)):
    series = service.snapshot_series(session, account_id)
    out = {"portfolio": [{"date": d.isoformat(), "total_rub": float(v)}
                         for d, v in series]}
    if with_benchmark:
        bench = service.benchmark_series(session)
        if bench:
            base = bench[0][1]
            p0 = series[0][1] if series else None
            out["benchmark"] = [
                {"date": d.isoformat(),
                 "total_rub": float(v),
                 "indexed_to_portfolio": float(v / base * p0) if p0 else float(v)}
                for d, v in bench]
    return out


@router.get("/tax/summary")
def tax_summary(year: int | None = None, session: Session = Depends(get_session)):
    return service.tax_summary(session, year or dt.date.today().year)


@router.get("/tax/harvest")
def tax_harvest(account_id: int | None = None,
                session: Session = Depends(get_session)):
    return service.harvest(session, account_id=account_id)


@router.get("/tax/ldv")
def tax_ldv(window_days: int = 180, account_id: int | None = None,
            session: Session = Depends(get_session)):
    return service.ldv_list(session, window_days=window_days, account_id=account_id)


@router.get("/index")
def index_page(account_id: int | None = None,
               min_weight: float | None = Query(default=None, ge=0, le=100),
               session: Session = Depends(get_session)):
    return service.index_page(session, account_id=account_id,
                              min_weight_pct=min_weight)


@router.get("/index/constituents")
def index_constituents(account_id: int | None = None,
                       min_weight: float | None = Query(default=None, ge=0, le=100),
                       session: Session = Depends(get_session)):
    """Весь состав IMOEX: веса, цель, что держим, что исключено из подбора."""
    return service.index_constituents(session, account_id=account_id,
                                      min_weight_pct=min_weight)


@router.get("/optimize/exclusions")
def optimize_exclusions(session: Session = Depends(get_session)):
    return service.list_exclusions(session)


@router.post("/optimize/exclusions")
def add_optimize_exclusion(body: ExclusionIn,
                           session: Session = Depends(get_session)):
    """Не покупать эту бумагу: её вес перераспределяется на остальные."""
    return service.add_exclusion(session, body.ticker, body.note)


@router.delete("/optimize/exclusions/{ticker}")
def remove_optimize_exclusion(ticker: str, session: Session = Depends(get_session)):
    return service.remove_exclusion(session, ticker)


@router.get("/optimize/buy")
def optimize_buy(amount: float | None = None, account_id: int | None = None,
                 min_weight: float | None = Query(default=None, ge=0, le=100),
                 strategy: str = Query(default="proportional",
                                       pattern="^(proportional|targeted|clean|dca)$"),
                 scope: str = Query(default="portfolio",
                                    pattern="^(portfolio|index)$"),
                 preset: str | None = None,
                 sync: bool = False,
                 merge_preferred: bool | None = None,
                 dca_months: int = Query(default=12, ge=1, le=60),
                 session: Session = Depends(get_session)):
    """Что докупить на `amount` (или на свободный кэш), чтобы стать ближе к индексу.
    preset=all_weather — классовый план к весам пресета (All Weather…); sync=true
    подтянет инструменты/цены пресета, если их нет в базе."""
    if preset:
        if sync:
            _sync_preset_universe(session, preset)
        return service.preset_buy_plan(session, preset, amount_rub=amount,
                                       account_id=account_id)
    return service.buy_plan(session, amount_rub=amount, account_id=account_id,
                            min_weight_pct=min_weight, strategy=strategy,
                            scope=scope, merge_preferred=merge_preferred,
                            dca_months=dca_months)


@router.get("/optimize/presets")
def optimize_presets():
    """Доступные пресеты стратегий (All Weather…) с классами и весами."""
    from app.core import presets as P
    return P.list_presets()


def _sync_preset_universe(session: Session, preset: str | None) -> dict | None:
    """Подтянуть инструменты и цены пресета по требованию (когда их нет)."""
    from app.config import get_settings as _gs
    from app.core import presets as P
    from app.providers.tinvest import TInvestRest
    from app.sync import jobs
    if not preset:
        return None
    wanted = P.wanted_instruments(session, preset)
    if not wanted:
        return None
    st = _gs()
    if not st.readonly_token:
        return None
    client = TInvestRest(st.readonly_token)
    try:
        return jobs.sync_universe(session, client, wanted)
    finally:
        client.close()


@router.get("/optimize/compare")
def optimize_compare(amount: float | None = None, account_id: int | None = None,
                     min_weight: float | None = Query(default=None, ge=0, le=100),
                     session: Session = Depends(get_session)):
    """Сравнение стратегий докупки на одной сумме (заявки/комиссии/сходимость)."""
    return service.optimize_compare(session, amount_rub=amount,
                                    account_id=account_id,
                                    min_weight_pct=min_weight)


@router.get("/optimize/losses")
def optimize_losses(amount: float | None = None, account_id: int | None = None,
                    session: Session = Depends(get_session)):
    """Что продать, чтобы сальдировать убытки (FIFO-корректный план)."""
    return service.loss_plan(session, target_rub=amount, account_id=account_id)


@router.get("/ai/status")
def ai_status():
    """Доступен ли ИИ-разбор (нужен AI_API_KEY в .env)."""
    from app import ai
    return ai.ai_status()


@router.post("/optimize/ai-review")
def optimize_ai_review(body: AiReviewIn, session: Session = Depends(get_session)):
    """ИИ-пост-оптимизация плана докупок: модель помечает имена, которые стоит
    отложить (avoid_now/defer) с фактом и источником, код пересобирает план без
    них. Если ИИ не настроен — 409 (режим опциональный)."""
    from app import ai
    if not ai.ai_status()["available"]:
        raise HTTPException(409, "ИИ не настроен (задайте AI_API_KEY в .env)")
    return ai.review_buy_plan(
        session, amount_rub=body.amount, account_id=body.account_id,
        min_weight_pct=body.min_weight, strategy=body.strategy, scope=body.scope,
        merge_preferred=body.merge_preferred, dca_months=body.dca_months)


@router.get("/calendar")
def calendar(session: Session = Depends(get_session)):
    return service.calendar(session)


@router.get("/bonds")
def bonds(account_id: int | None = None,
          session: Session = Depends(get_session)):
    return service.bonds_page(session, account_id=account_id)


@router.get("/bonds/search")
def bonds_search(q: str | None = None,
                 kind: str = Query(default="any",
                                   pattern="^(any|ofz|corporate|replaced|subordinated)$"),
                 min_rating: str | None = None,
                 max_maturity_years: float | None = Query(default=None, gt=0, le=50),
                 currency: str | None = None,
                 floating: str = Query(default="any", pattern="^(any|yes|no)$"),
                 perpetual: str = Query(default="any", pattern="^(any|yes|no)$"),
                 sort: str = Query(default="rating",
                                   pattern="^(rating|maturity|size|name)$"),
                 limit: int = Query(default=200, le=1000),
                 sync: bool = False,
                 session: Session = Depends(get_session)):
    """Поиск по всему рынку облигаций: рейтинги (min_rating=AAA), замещающие
    (kind=replaced), ОФЗ (kind=ofz), без плавающего купона (floating=no)…
    sync=true подтянет справочник из каталога брокера, если он пуст/устарел."""
    if sync:
        _sync_bond_catalog(session)
    return service.bond_search(session, q=q, kind=kind, min_rating=min_rating,
                               max_maturity_years=max_maturity_years,
                               currency=currency, floating=floating,
                               perpetual=perpetual, sort=sort, limit=limit)


def _sync_bond_catalog(session: Session) -> dict:
    from app.config import get_settings as _gs
    from app.providers.tinvest import TInvestRest
    from app.sync import jobs
    st = _gs()
    if not st.readonly_token:
        raise HTTPException(400, "READONLY_TOKEN не задан — каталог не синхронизировать")
    client = TInvestRest(st.readonly_token)
    try:
        return jobs.sync_bond_catalog(session, client)
    finally:
        client.close()


@router.get("/snapshots")
def snapshots(limit: int = Query(default=2000, le=5000),
              account_id: int | None = None,
              session: Session = Depends(get_session)):
    series = service.snapshot_series(session, account_id)[-limit:]
    return [{"date": d.isoformat(), "total_rub": float(v)} for d, v in series]


@router.get("/analytics/trades")
def analytics_trades(account_id: int | None = None,
                     session: Session = Depends(get_session)):
    """Сколько заработала каждая бумага: реализованное + доходы − налог
    (оценка) + нереализованное; XIRR на позицию, топ полезных/вредных."""
    return service.trades_page(session, account_id=account_id)


@router.get("/analytics/risk")
def analytics_risk(account_id: int | None = None,
                   session: Session = Depends(get_session)):
    """Риск-паспорт: волатильность/бета/max drawdown/Sharpe + структура
    (классы, валюты, топ-10, HHI, кэш)."""
    return service.risk_passport(session, account_id=account_id)


@router.get("/analytics/stress")
def analytics_stress(dates: str | None = None, account_id: int | None = None,
                     session: Session = Depends(get_session)):
    """Стресс-тесты: текущие позиции по ценам кризисных дат (авг-2015,
    окт-2020, фев-2022) + произвольные даты через ?dates=2020-03-23,..."""
    extra = ([dt.date.fromisoformat(s) for s in dates.split(",") if s.strip()]
             if dates else None)
    return service.stress_tests(session, account_id=account_id, dates=extra)


@router.get("/analytics/backtest")
def analytics_backtest(date: dt.date | None = None,
                        preset: str | None = "all_weather",
                        account_id: int | None = None,
                        session: Session = Depends(get_session)):
    """«Что было бы, если…»: текущие бумаги по ценам кризисной даты против того,
    как повёл бы себя тот же капитал, разложенный по весам пресета/IMOEX.
    Показывает итог и максимальную просадку от даты — ответ на «как не так
    просесть в 2022-м»."""
    return service.crisis_backtest(session, date=date, preset=preset,
                                   account_id=account_id)


@router.get("/iis")
def iis(session: Session = Depends(get_session)):
    """ИИС: вычет типа А по годам (лимит 400к), минимальный срок,
    предупреждения о досрочном закрытии/выводах."""
    return service.iis_page(session)


_WITHDRAW_CACHE: tuple[float, dict] | None = None   # (monotonic ts, ответ)
_WITHDRAW_LIVE_OK: bool | None = None    # None = ещё не пробовали; False = 404


@router.get("/withdraw-limits")
def withdraw_limits(refresh: bool = False,
                    session: Session = Depends(get_session)):
    """Сколько можно вывести без продажи бумаг. GetWithdrawLimits в REST-
    контуре не отдаётся (404, как и GetCash — только gRPC), поэтому берём
    кассу из последнего снапшота портфеля — это ровно те «свободные деньги»,
    что показывает приложение T-Инвестиций; если брокер вдруг отдаст живой
    лимит — перетрёт снапшот. Кэш 5 минут, чтобы не дёргать API."""
    global _WITHDRAW_CACHE, _WITHDRAW_LIVE_OK
    import time as _t

    import httpx

    from app.config import get_settings as _gs
    from app.providers.tinvest import TInvestError, TInvestRest
    if not refresh and _WITHDRAW_CACHE and _t.monotonic() - _WITHDRAW_CACHE[0] < 300:
        return _WITHDRAW_CACHE[1]
    st = _gs()
    snaps = service.latest_snapshots(session)
    out: dict = {"available": True, "source": "snapshot", "accounts": []}
    live = None
    if st.readonly_token and _WITHDRAW_LIVE_OK is not False:
        try:
            live = TInvestRest(st.readonly_token)
        except (TInvestError, httpx.HTTPError):
            live = None
    try:
        cash_db = service.cash_by_account(session)
        fx = service.fx_map(session)
        for acc in service.accounts_list(session):
            row: dict = {"account_id": acc.id, "name": acc.name}
            snap = snaps.get(acc.id)
            if snap is not None:
                row["withdrawable_rub"] = float(snap.cash_rub)
            else:
                row["withdrawable_rub"] = float(cash_db.get(acc.id, 0))
            row["source"] = "snapshot"
            if live is not None:
                try:
                    w = live.get_withdraw_limits(acc.ext_id)
                    row["withdrawable_rub"] = round(sum(
                        (float(v) * float(fx.get(c, 1))
                         for c, v in w["limits"].items()), 0.0), 2)
                    row["blocked_rub"] = round(sum(
                        (float(v) * float(fx.get(c, 1))
                         for c, v in w["blocked"].items()), 0.0), 2)
                    row["source"] = "broker"
                    out["source"] = "broker"
                    _WITHDRAW_LIVE_OK = True
                except (TInvestError, httpx.HTTPError):
                    _WITHDRAW_LIVE_OK = False   # REST: метод 404 — больше не зовём
            out["accounts"].append(row)
    finally:
        if live is not None:
            live.close()
    out["note"] = ("по последнему снимку портфеля брокера (gRPC-метод "
                   "GetWithdrawLimits в REST недоступен); «зарезервировано» "
                   "появится, если брокер начнёт отдавать живой лимит")
    out["as_of"] = dt.datetime.now().isoformat(timespec="seconds")
    _WITHDRAW_CACHE = (_t.monotonic(), out)
    return out
