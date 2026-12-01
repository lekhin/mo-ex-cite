"""Demo data: synthetic 3.5-year history so the whole stack (recalc, API, UI)
runs without a T-Invest token. Deterministic.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core import models as m
from app.sync.jobs import ensure_user, recalc

ZERO = Decimal(0)
D = Decimal


def _h(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


INSTRUMENTS = [
    # figi, ticker, kind, lot, currency, start_price, vol, sector
    ("FSGWLSYBBGT5", "SBER", "share", 10, "RUB", D("280"), D("0.02"), "banks"),
    ("BBG0047NQTK7", "GAZP", "share", 1, "RUB", D("120"), D("0.025"), "oil_gas"),
    ("BBG007RNrFQ6".upper(), "LKOH", "share", 1, "RUB", D("6500"), D("0.02"), "oil_gas"),
    ("BBG000B9XRY4", "ROSN", "share", 1, "RUB", D("480"), D("0.02"), "oil_gas"),
    ("BBG007L7CNK9", "GMKN", "share", 1, "RUB", D("8200"), D("0.02"), "metals_chem"),
    ("BYYRVBBROTX4", "MTSS", "share", 10, "RUB", D("2200"), D("0.025"), "telecom"),
    ("BBG0047NPQL1", "PLZL", "share", 1, "RUB", D("4200"), D("0.03"), "metals_chem"),
    ("BBG009DQ57W1", "SBMX", "etf", 1, "RUB", D("110"), D("0.015"), "funds"),
    ("SU26243FEH9", "26243", "bond", 1, "RUB", D("92"), D("0.002"), "sovereign"),
    # классовые прокси: бенчмарк IMOEX, ETF облигаций и золота — без них
    # не работают риск-паспорт и кризисный бэктест в демо-режиме
    ("DEMOIMOEX", "BENCH", "other", 1, "RUB", D("2800"), D("0.012"), "index"),
    ("DEMOOBLG", "OBLG", "etf", 1, "RUB", D("110"), D("0.003"), "funds"),
    ("DEMOGOLD", "GOLD", "etf", 1, "RUB", D("4200"), D("0.012"), "funds"),
]

# synthetic IMOEX-like weights (%)
WEIGHTS = {"SBER": 14.5, "GAZP": 9.8, "LKOH": 8.2, "ROSN": 7.9, "GMKN": 7.7,
           "MTSS": 4.1, "PLZL": 3.9, "SBMX": 0.0, "TATN": 6.1, "NVTK": 5.4,
           "X5": 4.8, "MGNT": 3.6, "YDEX": 3.2, "ALRS": 2.9, "AFLT": 2.7,
           "POLY": 2.1, "RUAL": 1.9, "CHMF": 1.8, "NORIL": 5.2, "SNGS": 1.5}


def seed(session: Session, force: bool = False,
         today: dt.date | None = None, seed_no: int = 42) -> dict:
    today = today or dt.date.today()
    rng = random.Random(seed_no)
    if session.scalar(sa.select(m.Operation).limit(1)) and not force:
        return {"skipped": True}
    if force:
        for tbl in (m.FifoMatch, m.TaxLot, m.Event, m.PositionSnapshot, m.Snapshot,
                    m.Operation, m.SyncState, m.BondCoupon, m.Dividend,
                    m.PriceDaily, m.IndexWeight, m.FxRate,
                    m.BondCatalog,
                    m.TargetWeight, m.Strategy, m.Portfolio,
                    m.Account, m.BondParams, m.Instrument, m.IndexExclusion):
            session.execute(sa.delete(tbl))
        session.commit()

    user = ensure_user(session)
    acc = m.Account(user_id=user.id, ext_id="DEMO", name="Демо-брокерский", kind="broker")
    acc_iis = m.Account(user_id=user.id, ext_id="DEMO-IIS", name="Демо-ИИС (тип А)",
                        kind="iis")
    session.add_all([acc, acc_iis])
    session.flush()
    session.add(m.SyncState(account_id=acc.id))
    session.add(m.SyncState(account_id=acc_iis.id))
    session.add(m.Portfolio(user_id=user.id, name="Основной", kind="real",
                            account_id=acc.id))
    session.add(m.Portfolio(user_id=user.id, name="ИИС", kind="real",
                            account_id=acc_iis.id))

    instr: dict[str, m.Instrument] = {}
    for figi, ticker, kind, lot, cur, p0, vol, sector in INSTRUMENTS:
        i = m.Instrument(figi=figi, ticker=ticker, kind=kind, lot=lot, currency=cur,
                         nominal=D("1000") if kind == "bond" else None,
                         sector=sector, name=ticker)
        session.add(i)
        session.flush()
        instr[ticker] = i
        if kind == "bond":
            session.add(m.BondParams(
                instrument_id=i.id, maturity=today + dt.timedelta(days=900),
                offer_date=None, coupon_kind="fixed", coupon_interval_days=182,
                current_nominal=D("1000"),
            ))

    # ---- демо-каталог облигаций (поиск/фильтры/пресеты работают offline) ----
    demo_catalog = [
        # figi, ticker, name, class, maturity(+дней), rating
        ("TCSDEMO26243", "26243", "ОФЗ 26243", "TQOB", 365 * 13, None),
        ("TCSDEMO26244", "26244", "ОФЗ 26244", "TQOB", 365 * 14, None),
        ("TCSDEMO26238", "26238", "ОФЗ 26238", "TQOB", 365 * 8, None),
        ("TCSDEMO26239", "26239", "ОФЗ 26239", "TQOB", 365 * 7, None),
        ("TCSDEMOGAZP1", "RU000A10DT08", "Газпром капитал БО-003Р-20", "TQCB",
         365 * 2, "AAA"),
        ("TCSDEMOMMK1", "RU000A1022E6", "ПР-Лизинг БО 002Р-01", "TQCB",
         365 * 3, "BBB+"),
        ("TCSDEMOGAZP2", "RU000A10FTQ3", "Газпром нефть БО 003P-12R", "TQCB",
         365, "AAA"),
    ]
    for cfigi, cticker, cname, cclass, cdays, crating in demo_catalog:
        session.add(m.BondCatalog(
            figi=cfigi, isin=cticker,
            ticker=cticker, name=cname, class_code=cclass,
            currency="RUB", lot=1, nominal=D("1000"),
            maturity=today + dt.timedelta(days=cdays), coupon_per_year=2,
            floating=False, perpetual=False, subordinated=False,
            replaced=("003P-12R" in cname),   # демо-замещающий выпуск
            qual_only=False, liquidity=True, tradable=True,
            rating_level=crating,
            rating_rank={"AAA": 22, "BBB+": 15}.get(crating or ""),
            rating_agency="АКРА" if crating else None,
            rating_date=today if crating else None,
            issue_size=10_000_000, country_risk="Россия",
            sector="government" if cclass == "TQOB" else "financial",
        ))

    # ---- prices: random walk per trading day ----
    start = today - dt.timedelta(days=365 * 4)
    prices: dict[str, dict[dt.date, Decimal]] = {}
    for figi, ticker, kind, lot, cur, p0, vol, sector in INSTRUMENTS:
        px, series, d = p0, {}, start
        while d <= today:
            if d.weekday() < 5:
                drift = D(str(rng.uniform(-0.0015, 0.0018)))
                px = max(px * (1 + drift + D(str(rng.uniform(-float(vol), float(vol))))),
                         p0 / D("5"))
                if kind == "bond":
                    px = min(max(px, D("70")), D("104"))
                series[d] = px
            d += dt.timedelta(days=1)
        prices[ticker] = series
        for d, v in series.items():
            session.add(m.PriceDaily(instrument_id=instr[ticker].id, date=d,
                                     close=v.quantize(D("0.0001"))))

    ops: list[m.Operation] = []

    def add_op(kind, traded_at, ticker, qty, payment, price=None, fee=ZERO, cur="RUB",
               account=None):
        i = instr.get(ticker) if ticker else None
        a = account or acc
        ops.append(m.Operation(
            account_id=a.id, instrument_id=i.id if i else None, kind=kind,
            traded_at=traded_at, qty=qty, price=price, payment=payment,
            currency=cur, commission=fee,
            dedupe_hash=_h(a.ext_id, str(i.figi if i else ""), kind,
                           traded_at.isoformat(), str(qty), str(payment), cur),
            raw_json="{}",
        ))

    # deposits monthly
    d = start
    while d <= today:
        if d.day == 5:
            add_op("deposit", dt.datetime.combine(d, dt.time(10), dt.UTC).replace(tzinfo=None),
                   None, ZERO, D("50000"))
        d += dt.timedelta(days=1)

    # buys: chase a rough index mix with monthly buys (skip first 3 months)
    buy_tickers = [t for t in ("SBER", "GAZP", "LKOH", "ROSN", "GMKN", "MTSS",
                               "PLZL", "SBMX", "26243") if t in instr]
    d = start + dt.timedelta(days=100)
    while d <= today - dt.timedelta(days=30):
        if d.day == 10:
            for t in rng.sample(buy_tickers, k=4):
                i = instr[t]
                price = prices[t][max(k for k in prices[t] if k <= d)]
                lots = rng.choice([1, 1, 2, 3])
                qty = i.lot * lots
                gross = qty * price
                fee = (gross * D("0.0005")).quantize(D("0.01"))
                add_op("buy", dt.datetime.combine(d, dt.time(12), dt.UTC).replace(tzinfo=None),
                       t, D(qty), -gross.quantize(D("0.01")), price, fee)
                # fee as its own cash op, like the real broker does
                add_op("fee", dt.datetime.combine(d, dt.time(13), dt.UTC).replace(tzinfo=None),
                       t, ZERO, -fee)
        d += dt.timedelta(days=1)

    # targeted harvest scenario: GAZP bought high, sells at a loss this year
    instr["GAZP"]
    long_ago = today - dt.timedelta(days=430)
    px_hi = prices["GAZP"][max(k for k in prices["GAZP"] if k <= long_ago)] * D("1.45")
    add_op("buy", dt.datetime.combine(long_ago, dt.time(12), dt.UTC).replace(tzinfo=None),
           "GAZP", D("100"), -(D("100") * px_hi).quantize(D("0.01")), px_hi.quantize(D("0.01")))
    sell_day = today - dt.timedelta(days=40)
    px_lo = prices["GAZP"][max(k for k in prices["GAZP"] if k <= sell_day)] * D("0.8")
    add_op("sell", dt.datetime.combine(sell_day, dt.time(12), dt.UTC).replace(tzinfo=None),
           "GAZP", D("100"), (D("100") * px_lo).quantize(D("0.01")), px_lo.quantize(D("0.01")))

    # profit-taking sell (tests positive base): SBER 2 years ago, sell this year
    sber_buy = today - dt.timedelta(days=730)
    p = prices["SBER"][max(k for k in prices["SBER"] if k <= sber_buy)]
    add_op("buy", dt.datetime.combine(sber_buy, dt.time(12), dt.UTC).replace(tzinfo=None),
           "SBER", D("100"), -(D("100") * p).quantize(D("0.01")), p)
    sber_sell = today - dt.timedelta(days=25)
    p2 = prices["SBER"][max(k for k in prices["SBER"] if k <= sber_sell)] * D("1.3")
    add_op("sell", dt.datetime.combine(sber_sell, dt.time(12), dt.UTC).replace(tzinfo=None),
           "SBER", D("100"), (D("100") * p2).quantize(D("0.01")), p2.quantize(D("0.01")))

    # dividends (2x year per stock) + coupon (semiannual) + one amortization
    for t in ("SBER", "LKOH", "MTSS", "PLZL"):
        d = start + dt.timedelta(days=180)
        while d <= today:
            if d.month in (6, 11) and d.day == 12:
                px = prices[t][max(k for k in prices[t] if k <= d)]
                add_op("dividend",
                       dt.datetime.combine(d, dt.time(9), dt.UTC).replace(tzinfo=None),
                       t, ZERO, (D("5000") * (px / p0)).quantize(D("0.01")))
            d += dt.timedelta(days=1)
    d = start + dt.timedelta(days=90)
    n_coupons = 0
    while d <= today:
        if d.month in (3, 9) and d.day == 10:
            add_op("coupon", dt.datetime.combine(d, dt.time(9), dt.UTC).replace(tzinfo=None),
                   "26243", ZERO, D("4415"))
            n_coupons += 1
            if n_coupons == 3:  # amortization event
                add_op("amortization",
                       dt.datetime.combine(d + dt.timedelta(days=7), dt.time(9),
                                           dt.UTC).replace(tzinfo=None),
                       "26243", ZERO, D("10000"))
        d += dt.timedelta(days=1)
    # --- ИИС: долгосрочные покупки (ЛДВ уже выдержан + один лот в окне риска) ---
    d = start
    while d <= today:
        if d.day == 7:
            add_op("deposit", dt.datetime.combine(d, dt.time(10), dt.UTC).replace(tzinfo=None),
                   None, ZERO, D("30000"), account=acc_iis)
        d += dt.timedelta(days=1)
    for t in ("SBER", "LKOH", "GMKN"):
        d = start + dt.timedelta(days=30)
        while d <= today - dt.timedelta(days=200):
            if d.day == 15:
                i = instr[t]
                price = prices[t][max(k for k in prices[t] if k <= d)]
                lots = rng.choice([1, 2])
                qty = i.lot * lots
                gross = qty * price
                add_op("buy",
                       dt.datetime.combine(d, dt.time(12), dt.UTC).replace(tzinfo=None),
                       t, D(qty), -(gross * D("1.0005")).quantize(D("0.01")), price,
                       account=acc_iis)
            d += dt.timedelta(days=1)
    # one IIS lot bought ~2.7 years ago: ЛДВ date inside the 90-day warning window
    ldv_soon_day = today + dt.timedelta(days=rng.randint(20, 80))
    bought_at = ldv_soon_day - dt.timedelta(days=365 * 3)
    price = prices["SBER"][max(k for k in prices["SBER"] if k <= bought_at)]
    add_op("buy", dt.datetime.combine(bought_at, dt.time(12), dt.UTC).replace(tzinfo=None),
           "SBER", D("50"), -(D("50") * price).quantize(D("0.01")), price,
           account=acc_iis)

    # bond coupon schedule for НКД
    b26 = instr["26243"]
    for k in range(-3, 3):
        pay = today.replace(month=3, day=10) + dt.timedelta(days=365 // 2 * k)
        session.add(m.BondCoupon(instrument_id=b26.id, pay_date=pay,
                                 amount=D("44.15")))
        session.flush()
    # dividend calendar
    session.add(m.Dividend(instrument_id=instr["SBER"].id,
                           record_date=today + dt.timedelta(days=45),
                           per_share=D("25"), currency="RUB"))

    # index weights snapshot (yesterday)
    y = today - dt.timedelta(days=1)
    for t, w in WEIGHTS.items():
        session.add(m.IndexWeight(index_id="IMOEX", date=y, ticker=t, weight=w))
    # fx
    session.add(m.FxRate(date=today, currency="RUB", rate_rub=D(1)))
    session.add(m.FxRate(date=today, currency="USD", rate_rub=D("98.5")))

    session.bulk_save_objects(ops)
    session.commit()

    # daily snapshots: replay holdings day by day (the API never gives history)
    by_day: dict[dt.date, list[m.Operation]] = {}
    for o in ops:
        by_day.setdefault(o.traded_at.date(), []).append(o)
    id2ticker = {instr[t].id: t for (_f, t, _k, _l, _c, _p, _v, _s) in INSTRUMENTS}
    accounts = {acc.id: acc, acc_iis.id: acc_iis}
    holdings: dict[tuple[int, int], Decimal] = {}   # (account, instrument) -> qty
    cash: dict[int, Decimal] = {acc.id: ZERO, acc_iis.id: ZERO}
    d = start
    while d <= today:
        for o in by_day.get(d, []):
            cash[o.account_id] = cash.get(o.account_id, ZERO) + o.payment
            if o.instrument_id and o.kind in ("buy", "sell"):
                sign = D(1) if o.kind == "buy" else D(-1)
                k = (o.account_id, o.instrument_id)
                holdings[k] = holdings.get(k, ZERO) + sign * o.qty
        if d.weekday() < 5:
            per_acc: dict[int, Decimal] = {aid: ZERO for aid in accounts}
            for (aid, iid), qty in holdings.items():
                if qty <= 0:
                    continue
                tkr = id2ticker.get(iid)
                price = prices.get(tkr or "", {}).get(d)
                if price is None:
                    continue
                inst = instr[tkr]
                if inst.kind == "bond":
                    per_acc[aid] += qty * inst.nominal * price / D(100)
                else:
                    per_acc[aid] += qty * price
            for aid in accounts:
                sec = per_acc[aid]
                if sec == 0 and cash.get(aid, ZERO) == 0:
                    continue
                session.add(m.Snapshot(account_id=aid, date=d,
                                       total_rub=sec + cash.get(aid, ZERO),
                                       cash_rub=cash.get(aid, ZERO), securities_rub=sec))
        d += dt.timedelta(days=1)
    session.commit()
    # default strategy for the real portfolio
    strat = m.Strategy(portfolio_id=None, kind="index_track",
                       params_json=json.dumps({"index": "IMOEX", "coverage": 0.95}))
    session.add(strat)
    session.flush()
    for t, w in WEIGHTS.items():
        if t in instr and w > 0:
            session.add(m.TargetWeight(strategy_id=strat.id, date=y,
                                       instrument_id=instr[t].id, weight=w / 100.0))
    session.commit()
    stats = recalc(session, year=today.year)
    return {"operations": len(ops), **stats}
