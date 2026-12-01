"""Service layer: read-side aggregates over the DB for the API.

A user may hold several accounts (broker, IIS, ...). Every read function takes
`account_id=None` meaning "all accounts aggregated"; a concrete id narrows it.
Tax note: each broker is a tax agent for its own accounts, so the year summary
is computed per account and then totaled (bases do not cross accounts
until filed via 3-НДФЛ).
"""
from __future__ import annotations

import datetime as dt
import json
import math
from decimal import Decimal

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import bonds as B
from app.core import models as m
from app.core import presets as P
from app.core import tax as T
from app.core.index import coverage_of, drift, share_class_of, trim_weights
from app.core.optimize import harvest_orders
from app.core.portfolio import (
    Flow,
    PositionValue,
    allocate,
    daily_returns,
    max_drawdown,
    portfolio_xirr,
    sharpe,
    twr,
    volatility,
    weights,
    xirr,
)
from app.core.rebalance import (
    Action,
    Holding,
    allocate_proportional,
    allocate_targeted,
    plan_rebalance,
)

ZERO = Decimal(0)
D = Decimal


# ---------------- primitives ----------------

def latest_prices(session: Session) -> dict[int, tuple[Decimal, dt.date]]:
    sub = (sa.select(m.PriceDaily.instrument_id,
                     sa.func.max(m.PriceDaily.date).label("d"))
           .group_by(m.PriceDaily.instrument_id).subquery())
    rows = session.execute(
        sa.select(m.PriceDaily).join(
            sub, sa.and_(m.PriceDaily.instrument_id == sub.c.instrument_id,
                         m.PriceDaily.date == sub.c.d)))
    return {r.instrument_id: (r.close, r.date) for r in rows.scalars()}


def fx_map(session: Session) -> dict[str, Decimal]:
    last_date = session.scalar(sa.select(sa.func.max(m.FxRate.date)))
    if not last_date:
        return {"RUB": D(1)}
    return {r.currency: r.rate_rub for r in session.scalars(
        sa.select(m.FxRate).where(m.FxRate.date == last_date))}


def nkd_per_bond(session: Session, inst_id: int, on_date: dt.date) -> Decimal:
    sched = [(c.pay_date, c.amount) for c in session.scalars(
        sa.select(m.BondCoupon).where(m.BondCoupon.instrument_id == inst_id))]
    if not sched:
        return ZERO
    return B.accrued_from_schedule(sched, on_date)


def accounts_list(session: Session) -> list[m.Account]:
    return list(session.scalars(sa.select(m.Account).order_by(m.Account.id)))


def instrument_map(session: Session) -> dict[str, dict]:
    """ticker -> короткая карточка для тултипов (что это за бумага). Тикеры
    могут повторяться в разных классовых кодах — берём первую запись; поля
    берём из каталога/параметров облигаций, уже синхронизованных в БД."""
    out: dict[str, dict] = {}
    for i in session.scalars(sa.select(m.Instrument).order_by(m.Instrument.id)):
        if not i.ticker or i.ticker in out:
            continue
        bp = i.bond_params
        out[i.ticker] = {
            "name": i.name or i.ticker, "kind": i.kind, "currency": i.currency,
            "lot": i.lot, "sector": i.sector, "isin": i.isin,
            "class_code": i.class_code,
            "maturity": bp.maturity.isoformat() if bp and bp.maturity else None,
            "offer_date": bp.offer_date.isoformat() if bp and bp.offer_date else None,
            "nominal": float(bp.current_nominal) if bp and bp.current_nominal else None,
            "face_currency": (bp.face_currency if bp else None) or None,
        }
    return out


def account_label(kind: str) -> str:
    """Человекочитаемый тип счёта, включая тип вычета ИИС из настроек."""
    st = get_settings()
    if kind == "iis":
        return f"ИИС · тип {st.iis_deduction_type}"
    return {"broker": "брокерский", "other": "ЦФА/иное"}.get(kind, kind)


def open_cost(session: Session,
              account_id: int | None = None) -> dict[int, tuple[Decimal, Decimal]]:
    """instrument -> (qty_left, cost_rub) summed over live tax lots."""
    q = sa.select(m.TaxLot).where(m.TaxLot.qty_left > 0)
    if account_id:
        q = q.where(m.TaxLot.account_id == account_id)
    out: dict[int, tuple[Decimal, Decimal]] = {}
    for lot in session.scalars(q):
        qty, cost = out.get(lot.instrument_id, (ZERO, ZERO))
        out[lot.instrument_id] = (qty + lot.qty_left, cost + lot.qty_left * lot.unit_cost)
    return out


def ldv_protected(session: Session, today: dt.date,
                  account_id: int | None = None) -> dict[int, Decimal]:
    q = sa.select(m.TaxLot).where(m.TaxLot.qty_left > 0, m.TaxLot.ldv_date > today)
    if account_id:
        q = q.where(m.TaxLot.account_id == account_id)
    out: dict[int, Decimal] = {}
    for lot in session.scalars(q):
        out[lot.instrument_id] = out.get(lot.instrument_id, ZERO) + lot.qty_left
    return out


def latest_snapshots(session: Session,
                     account_id: int | None = None) -> dict[int, m.Snapshot]:
    """Latest Snapshot per account (broker-reported totals: cash, securities)."""
    sub = (sa.select(m.Snapshot.account_id,
                    sa.func.max(m.Snapshot.date).label("maxd"))
           .group_by(m.Snapshot.account_id).subquery())
    q = (sa.select(m.Snapshot)
         .join(sub, sa.and_(m.Snapshot.account_id == sub.c.account_id,
                            m.Snapshot.date == sub.c.maxd)))
    if account_id:
        q = q.where(m.Snapshot.account_id == account_id)
    return {s.account_id: s for s in session.scalars(q)}


def snapshot_positions(session: Session,
                       account_id: int | None = None) -> dict[int, dict] | None:
    """instrument_id -> aggregated latest PositionSnapshot rows (broker truth:
    qty, RUB price/value/НКД). None when no snapshot positions exist (demo)."""
    sub = (sa.select(m.Snapshot.account_id,
                    sa.func.max(m.Snapshot.date).label("maxd"))
           .group_by(m.Snapshot.account_id).subquery())
    q = (sa.select(m.PositionSnapshot)
         .join(m.Snapshot, m.Snapshot.id == m.PositionSnapshot.snapshot_id)
         .join(sub, sa.and_(m.Snapshot.account_id == sub.c.account_id,
                            m.Snapshot.date == sub.c.maxd)))
    if account_id:
        q = q.where(m.Snapshot.account_id == account_id)
    out: dict[int, dict] = {}
    for ps in session.scalars(q):
        a = out.setdefault(ps.instrument_id, {
            "qty": ZERO, "value_rub": ZERO, "nkd_rub": ZERO, "price": ps.price})
        a["qty"] += ps.qty
        a["value_rub"] += ps.value_rub
        a["nkd_rub"] += ps.nkd_rub
    return out or None


def cash_by_account(session: Session,
                    account_id: int | None = None) -> dict[int, Decimal]:
    q = (sa.select(m.Operation.account_id, sa.func.sum(m.Operation.payment))
         .group_by(m.Operation.account_id))
    if account_id:
        q = q.where(m.Operation.account_id == account_id)
    return {acc_id: Decimal(total or 0) for acc_id, total in session.execute(q)}


def qty_by_instrument(session: Session,
                      account_id: int | None = None) -> dict[int, Decimal]:
    q = (sa.select(m.Operation.instrument_id, sa.func.sum(
            sa.case((m.Operation.kind == "buy", m.Operation.qty),
                    (m.Operation.kind == "sell", -m.Operation.qty))))
         .where(m.Operation.instrument_id.is_not(None))
         .group_by(m.Operation.instrument_id))
    if account_id:
        q = q.where(m.Operation.account_id == account_id)
    return {iid: Decimal(total or 0) for iid, total in session.execute(q)}


def held_qty_map(session: Session,
                 account_id: int | None = None) -> dict[int, Decimal]:
    """Держимые количества. Биржевые остатки берём из снимка брокера: в
    операциях погашение облигации приходит без количества (quantity=0), поэтому
    sum(buy)-sum(sell) оставляет уже погашенные выпуски «открытыми». Если
    снимков нет (демо-режим, счета без операций) — считаем по операциям."""
    qtys = qty_by_instrument(session, account_id)
    snaps = snapshot_positions(session, account_id)
    if not snaps:
        return qtys
    acc_q = sa.select(m.Operation.account_id).distinct()
    if account_id:
        acc_q = acc_q.where(m.Operation.account_id == account_id)
    active = {a for (a,) in session.execute(acc_q)}
    snap_acc = {s.account_id for s in latest_snapshots(session, account_id).values()}
    if not active <= snap_acc:     # есть счета без снимков — остаток по операциям
        return qtys
    out = {iid: q for iid, q in qtys.items() if iid in snaps}
    for iid, row in snaps.items():
        out[iid] = row["qty"]      # количества брокера точнее (включая лоты ЦФА)
    return out


def matches_of(session: Session, account_id: int | None = None) -> list[T.Match]:
    q = sa.select(m.FifoMatch)
    if account_id:
        q = q.where(m.FifoMatch.account_id == account_id)
    return [T.Match(sell_op_id=r.sell_op_id, lot_id=r.lot_id, qty=r.qty,
                    proceeds=r.proceeds, cost=r.cost, held_days=r.held_days,
                    year=r.year, base_kind=r.base_kind, account_id=r.account_id)
            for r in session.scalars(q)]


# ---------------- portfolio ----------------

def split_factor(session: Session, iid: int) -> int:
    """Целый множитель дробления акции (1:N), если он был.

    MOEX/T-API ретро-корректирует исторические котировки под дробление
    (у T-Технологий и Полюса 1:10), а цены в операциях остаются
    предсплитовыми. Тогда цена сделки стабильно в N раз выше close той
    же даты, а количество бумаг в снапшоте брокера — в N раз больше, чем в
    историях операций. Для облигаций отношение цены сделки к котировке —
    это номинал, поэтому метод возвращает N только для акций/ETF и только
    когда все «подозрительные» (≥2×) отношения согласованно дают одно целое
    N; иначе 1 (дробления не было)."""
    kind = session.scalar(sa.select(m.Instrument.kind)
                          .where(m.Instrument.id == iid))
    if kind not in ("share", "etf"):
        return 1
    ops = session.execute(
        sa.select(m.Operation.traded_at, m.Operation.price)
        .where(m.Operation.instrument_id == iid,
               m.Operation.kind.in_(("buy", "sell")),
               m.Operation.price > 0)).all()
    if len(ops) < 2:
        return 1
    closes = dict(session.execute(
        sa.select(m.PriceDaily.date, m.PriceDaily.close)
        .where(m.PriceDaily.instrument_id == iid)).all())
    ratios = []
    for ts, px in ops:
        cl = closes.get(ts.date())
        if cl and cl > 0:
            r = float(px) / float(cl)
            if r >= 2:
                ratios.append(r)
    if len(ratios) < 2:
        return 1
    ratios.sort()
    n = round(ratios[len(ratios) // 2])
    if n >= 2 and all(abs(r / n - 1) < 0.15 for r in ratios):
        return n
    return 1


def _lots_in_current_scale(session: Session,
                           lots_rows: list[m.TaxLot]) -> list[T.Lot]:
    """Налоговые лоты в текущем масштабе цен: лоты, открытые до дробления
    (1:N), получают количество ×N и себестоимость ÷N (сумма не меняется) —
    иначе harvest предлагает «продать» 19 долевых бумаг по цене 285 ₽, хотя
    после сплита на руках 190."""
    fac: dict[int, int] = {}
    out = []
    for l in lots_rows:
        n = fac.setdefault(l.instrument_id, split_factor(session, l.instrument_id))
        out.append(T.Lot(account_id=l.account_id, instrument_id=l.instrument_id,
                         buy_op_id=l.buy_op_id, opened_at=l.opened_at,
                         qty_open=l.qty_open * n, qty_left=l.qty_left * n,
                         unit_cost=l.unit_cost / n, ldv_date=l.ldv_date))
    return out


def positions(session: Session, today: dt.date | None = None,
              account_id: int | None = None) -> list[dict]:
    """Open positions. Preferred source: latest broker snapshot (exact qty and
    RUB valuation incl. currency cash-equivalents); falls back to operation
    history (demo mode / accounts never snapshotted)."""
    today = today or dt.date.today()
    prices = latest_prices(session)
    fx = fx_map(session)
    costs = open_cost(session, account_id)
    insts = {i.id: i for i in session.scalars(sa.select(m.Instrument))}
    snap = snapshot_positions(session, account_id)
    qtys = ({iid: a["qty"] for iid, a in snap.items()}
            if snap else qty_by_instrument(session, account_id))
    out = []
    for iid, qty in qtys.items():
        if qty <= 0 or iid not in insts:
            continue
        inst = insts[iid]
        nkd = ZERO
        if inst.kind == "bond":
            nominal = (inst.bond_params.current_nominal if inst.bond_params
                       and inst.bond_params.current_nominal else inst.nominal) or ZERO
            nkd = nkd_per_bond(session, iid, today) * qty
        if snap and iid in snap:
            # broker snapshot: RUB values straight from the API
            row = snap[iid]
            px, _ = prices.get(iid, (None, None))
            price = px if px is not None else row["price"]
            value_rub, nkd_rub = row["value_rub"], row["nkd_rub"] or nkd
        else:
            px, _ = prices.get(iid, (None, None))
            if px is None:
                continue
            price = px
            rate = fx.get(inst.currency.upper(), D(1))
            value_cur = (qty * nominal * px / D(100)
                         if inst.kind == "bond" else qty * px)
            value_rub, nkd_rub = value_cur * rate, nkd * rate
        fqty, cost = costs.get(iid, (ZERO, ZERO))
        if snap and iid in snap and fqty > 0 and qty != fqty:
            # Кэш-эквиваленты (CNYRUB_TOM и пр.) и бумаги после частичного
            # погашения: брокерский снапшот показывает другое количество, чем
            # операции. Сначала убираем дробление (после сплита 1:N операции
            # описывают в N раз меньше бумаг — T-Технологии показывали
            # «−1,29 млн ₽» бумажного убытка, как и приложение брокера),
            # оставшуюся разницу (неполная история сделок) пропорционируем.
            # Иначе П&Л смешивает две базы (юань = «−349к ₽» при реальной
            # позиции в 52 ₽). Реализованная П&Л при этом остаётся
            # корректной — она считается по FIFO-матчам, не отсюда.
            cost = cost * qty / (fqty * split_factor(session, iid))
        out.append({
            "instrument_id": iid, "figi": inst.figi, "ticker": inst.ticker, "name": inst.name,
            "kind": inst.kind, "sector": inst.sector, "currency": inst.currency,
            "lot": inst.lot, "qty": float(qty), "price": float(price),
            "value_rub": float(value_rub), "nkd_rub": float(nkd_rub),
            "cost_rub": float(cost), "unrealized_rub": float(value_rub - cost),
        })
    out.sort(key=lambda r: -r["value_rub"])
    return out


def account_breakdown(session: Session, today: dt.date | None = None) -> list[dict]:
    """Per-account totals (multi-account support). Broker snapshot wins when
    present — it is exactly what the broker app shows."""
    today = today or dt.date.today()
    snaps = latest_snapshots(session)
    out = []
    for acc in accounts_list(session):
        snap = snaps.get(acc.id)
        if snap is not None:
            cash, sec = Decimal(snap.cash_rub), Decimal(snap.securities_rub)
        else:
            pos = positions(session, today, account_id=acc.id)
            cash = cash_by_account(session, acc.id).get(acc.id, ZERO)
            sec = sum((D(str(p["value_rub"])) + D(str(p["nkd_rub"])) for p in pos), ZERO)
        out.append({"account_id": acc.id, "name": acc.name, "kind": acc.kind,
                        "status": acc.status, "cash_rub": float(cash),
                        "securities_rub": float(sec), "total_rub": float(sec + cash)})
    return out


def overview(session: Session, today: dt.date | None = None,
             account_id: int | None = None) -> dict:
    today = today or dt.date.today()
    pos = positions(session, today, account_id)
    snaps = latest_snapshots(session, account_id)
    if snaps:
        cash = sum((Decimal(s.cash_rub) for s in snaps.values()), ZERO)
        sec_total = sum((Decimal(s.securities_rub) for s in snaps.values()), ZERO)
    else:
        cash = sum(cash_by_account(session, account_id).values(), ZERO)
        sec_total = sum((D(str(p["value_rub"])) + D(str(p["nkd_rub"])) for p in pos), ZERO)
    total = sec_total + cash

    insts = {i.id: i for i in session.scalars(sa.select(m.Instrument))}
    pvals = [PositionValue(p["instrument_id"], D(str(p["qty"])), D(str(p["price"])),
                           D(str(p["value_rub"])), D(str(p["nkd_rub"])),
                           D(str(p["cost_rub"]))) for p in pos]
    alloc_kind = weights(allocate(pvals, {i: insts[i].kind for i in insts}))
    alloc_sector = weights(allocate(pvals, {i: insts[i].sector or "other" for i in insts}))
    alloc_ccy = weights(allocate(pvals, {i: insts[i].currency.upper() for i in insts}))
    alloc_ccy["RUB"] = alloc_ccy.get("RUB", 0.0) + (
        float(cash / total) if total > 0 else 0.0)

    series = snapshot_series(session, account_id)
    flows = deposits_withdrawals(session, account_id)
    rets = daily_returns(series, flows)
    deposits = [Flow(dd.date(), abs(Decimal(a))) for dd, a in session.execute(
        sa.select(m.Operation.traded_at, m.Operation.payment)
        .where(m.Operation.kind == "deposit")
        .where(m.Operation.account_id == account_id if account_id else sa.true()))]
    withdrawals = [Flow(dd.date(), abs(Decimal(a))) for dd, a in session.execute(
        sa.select(m.Operation.traded_at, m.Operation.payment)
        .where(m.Operation.kind == "withdraw")
        .where(m.Operation.account_id == account_id if account_id else sa.true()))]

    return {
        "total_rub": float(total), "cash_rub": float(cash),
        "securities_rub": float(sec_total),
        "positions": pos,
        "accounts": account_breakdown(session),
        "alloc_kind": alloc_kind, "alloc_sector": alloc_sector, "alloc_currency": alloc_ccy,
        "xirr": portfolio_xirr(deposits, withdrawals, total, today),
        "twr": twr(series, flows),
        "volatility": volatility(rets), "max_drawdown": max_drawdown(series),
        "sharpe": sharpe(rets),
        "fee_year": float(_sum_by_kind(session, today.year, "fee", account_id) or 0),
    }


def _sum_by_kind(session: Session, year: int, kind: str,
                 account_id: int | None = None) -> Decimal:
    q = (sa.select(sa.func.sum(m.Operation.payment))
         .where(m.Operation.kind == kind,
                sa.extract("year", m.Operation.traded_at) == year))
    if account_id:
        q = q.where(m.Operation.account_id == account_id)
    return abs(Decimal(session.execute(q).scalar() or 0))


def deposits_withdrawals(session: Session,
                         account_id: int | None = None) -> dict[dt.date, Decimal]:
    """Net external flows per day (for TWR)."""
    q = (sa.select(m.Operation.traded_at, sa.func.sum(m.Operation.payment))
         .where(m.Operation.kind.in_(("deposit", "withdraw")))
         .group_by(m.Operation.traded_at))
    if account_id:
        q = q.where(m.Operation.account_id == account_id)
    out: dict[dt.date, Decimal] = {}
    for d, total in session.execute(q):
        day = d.date() if isinstance(d, dt.datetime) else d
        out[day] = out.get(day, ZERO) + abs(Decimal(total or 0))
    return out


def snapshot_series(session: Session,
                    account_id: int | None = None) -> list[tuple[dt.date, Decimal]]:
    q = (sa.select(m.Snapshot.date, sa.func.sum(m.Snapshot.total_rub))
         .group_by(m.Snapshot.date).order_by(m.Snapshot.date))
    if account_id:
        q = q.where(m.Snapshot.account_id == account_id)
    return [(d, Decimal(t or 0)) for d, t in session.execute(q)]


def benchmark_series(session: Session) -> list[tuple[dt.date, Decimal]]:
    """Benchmark (IMOEX price index) stored in prices_daily under BENCH/MCFTR."""
    mc = session.scalar(sa.select(m.Instrument).where(
        m.Instrument.ticker.in_(("BENCH", "MCFTR"))))
    if not mc:
        return []
    return [(r.date, r.close) for r in session.scalars(
        sa.select(m.PriceDaily).where(m.PriceDaily.instrument_id == mc.id)
        .order_by(m.PriceDaily.date))]


def risk_metrics(session: Session, account_id: int | None = None,
                 window_days: int = 252) -> dict:
    """Tracking error и бета портфеля к IMOEX по дневным доходностям
    (последние window_days сессий, где есть и портфель, и бенчмарк).
    te = std(портфель − индекс) × √252; бета = cov/var. Кэш в базе снапшота
    занижает бету — это осознанно: считается портфель целиком."""
    port = snapshot_series(session, account_id)
    bench = benchmark_series(session)
    if len(port) < 30 or not bench:
        return {"available": False}
    p = pd.Series({d: float(v) for d, v in port}).sort_index().pct_change()
    b = pd.Series({d: float(v) for d, v in bench}).sort_index().pct_change()
    df = pd.concat([p, b], axis=1, keys=("port", "bench")).dropna()
    df = df.tail(window_days)
    if len(df) < 30:
        return {"available": False}
    diff = df["port"] - df["bench"]
    var_b = df["bench"].var(ddof=1)
    return {
        "available": True,
        "tracking_error_pct": round(float(diff.std(ddof=1)) * math.sqrt(252) * 100, 2),
        "beta": round(float(df["port"].cov(df["bench"]) / var_b), 3)
        if var_b > 0 else None,
        "correlation": round(float(df["port"].corr(df["bench"])), 3),
        "observations": len(df),
    }


# ---------------- analytics (M8) ----------------

def trades_page(session: Session, account_id: int | None = None) -> dict:
    """«Полезность операций»: сколько заработала каждая бумага за всю историю.

    По закрытым позициям — реализованная П&Л из FIFO-матчей (комиссии уже
    внутри: стоимость лота включает комиссию покупки, выручка — за вычетом
    комиссии продажи), плюс купоны/дивиденды, полученные пока держали, минус
    оценка НДФЛ (шкала из конфига; лоты, дотянутые до ЛДВ, не налогооблагаются).
    По открытым — нереализованная по текущей цене. XIRR считается по потокам
    позиции целиком (покупки, продажи, доходы) — честное сравнение коротких
    и длинных позиций. Налог здесь оценка: итоговый НДФЛ зависит от годового
    дохода целиком и сальдирования, а не от одной бумаги."""
    insts = {i.id: i for i in session.scalars(sa.select(m.Instrument))}
    mq = sa.select(m.FifoMatch).where(m.FifoMatch.base_kind == "market")
    if account_id:
        mq = mq.where(m.FifoMatch.account_id == account_id)
    matches = list(session.scalars(mq))
    sell_ops = {}
    if matches:
        sell_ops = {o.id: o for o in session.scalars(
            sa.select(m.Operation).where(
                m.Operation.id.in_({x.sell_op_id for x in matches})))}
    lots = {l.id: l for l in session.scalars(sa.select(m.TaxLot))}
    # купоны/дивиденды, полученные за время владения (payment уже в ₽)
    iq = (sa.select(m.Operation)
          .where(m.Operation.kind.in_(("dividend", "coupon")),
                 m.Operation.payment > 0))
    if account_id:
        iq = iq.where(m.Operation.account_id == account_id)
    income: dict[tuple[int, int], list[tuple[dt.date, Decimal]]] = {}
    for o in session.scalars(iq):
        if o.instrument_id:
            income.setdefault((o.account_id, o.instrument_id), []).append(
                (o.traded_at.date(), o.payment))
    # открытые позиции по каждому счёту отдельно: positions() без account_id
    # агрегирует все счета — иначе нереализованное удвоится в группах
    pos: dict[tuple[int, int], dict] = {}
    for acc_row in session.scalars(sa.select(m.Account)):
        for p in positions(session, account_id=acc_row.id):
            pos[(acc_row.id, p["instrument_id"])] = p
    st = get_settings()
    ldv_days = st.ldv_years * 366
    today = dt.date.today()

    groups: dict[tuple[int, int], dict] = {}
    for x in matches:
        op = sell_ops.get(x.sell_op_id)
        lot = lots.get(x.lot_id) if x.lot_id else None
        iid = (op.instrument_id if op and op.instrument_id
               else lot.instrument_id if lot else None)
        if iid is None:
            continue
        g = groups.setdefault((x.account_id, iid), {
            "invested": ZERO, "proceeds": ZERO, "realized": ZERO,
            "trades": 0, "wins": 0, "taxable": ZERO,
            "first_buy": None, "last_sell": None, "flows": {},
        })
        sell_d = op.traded_at.date() if op else None
        buy_d = lot.opened_at.date() if lot else sell_d
        g["invested"] += x.cost
        g["proceeds"] += x.proceeds
        g["realized"] += x.pnl
        g["trades"] += 1
        g["wins"] += 1 if x.pnl > 0 else 0
        if x.held_days < ldv_days and x.pnl > 0:
            g["taxable"] += x.pnl          # ЛДВ-лоты налогом не облагаются
        if buy_d:
            g["first_buy"] = min(g["first_buy"] or buy_d, buy_d)
            g["flows"][buy_d] = g["flows"].get(buy_d, ZERO) - x.cost
        if sell_d:
            g["last_sell"] = max(g["last_sell"] or sell_d, sell_d)
            g["flows"][sell_d] = g["flows"].get(sell_d, ZERO) + x.proceeds

    # сальдирование: убыточные позиции уменьшают базу прибыльных (годовая база
    # считается по всем бумагам вместе); без этого налог по «полезным» завышен
    gains = sum((min(g["realized"], ZERO) for g in groups.values()), ZERO)  # ≤ 0: убытки
    total_gain = sum((max(g["realized"], ZERO) for g in groups.values()), ZERO)
    offset = float(-min(gains, ZERO) / total_gain) if total_gain > 0 else 0.0
    offset = min(max(offset, 0.0), 1.0)
    rows = []
    for (acc, iid), g in groups.items():
        inst = insts.get(iid)
        if inst is None:
            continue
        p = pos.get((acc, iid))
        open_pos = bool(p and p["qty"] > 0)
        until = today if open_pos else g["last_sell"]
        got = sum((amt for (d, amt) in income.get((acc, iid), [])
                   if g["first_buy"] and g["first_buy"] <= d <= until), ZERO)
        for (d, amt) in income.get((acc, iid), []):
            if g["first_buy"] and g["first_buy"] <= d <= until:
                g["flows"][d] = g["flows"].get(d, ZERO) + amt
        flows = [Flow(date=d, amount=v) for d, v in g["flows"].items() if v]
        taxable = g["taxable"] * (Decimal(1) - D(str(offset)))
        rate = T.apply_brackets(taxable, st.tax_brackets) if taxable > 0 else ZERO
        unreal = D(str(p["unrealized_rub"])) if p and open_pos else ZERO
        open_val = D(str(p["value_rub"])) if p and open_pos else ZERO
        net = g["realized"] + got - rate
        r = xirr(flows) if len(flows) >= 2 else None
        rows.append({
            "ticker": inst.ticker, "name": inst.name, "kind": inst.kind,
            "account_id": acc,
            "opened_at": g["first_buy"].isoformat() if g["first_buy"] else None,
            "closed_at": (g["last_sell"].isoformat()
                          if g["last_sell"] and not open_pos else None),
            "trades": g["trades"], "win_rate_pct":
                round(g["wins"] / g["trades"] * 100, 1) if g["trades"] else 0,
            "invested_rub": float(g["invested"]),
            "realized_rub": float(g["realized"]),
            "income_rub": float(got),
            "est_tax_rub": float(rate),
            "net_rub": float(net),
            "xirr_pct": round(r * 100, 1) if r is not None else None,
            "unrealized_rub": float(unreal),
            "open_value_rub": float(open_val),
            "total_earned_rub": float(net + unreal),
            "status": "useful" if net + unreal >= 0 else "harmful",
        })
    rows.sort(key=lambda r: -r["total_earned_rub"])
    tot = {k: round(sum(r[k] for r in rows), 2) for k in
           ("invested_rub", "realized_rub", "income_rub", "est_tax_rub",
            "unrealized_rub", "total_earned_rub")}
    return {
        "rows": rows,
        "summary": {
            **tot,
            "positions": len(rows),
            "useful": sum(1 for r in rows if r["status"] == "useful"),
            "best": rows[0]["ticker"] if rows else None,
            "worst": rows[-1]["ticker"] if rows else None,
            "note": "налог — оценка по шкале НДФЛ на прибыль бумаги; ЛДВ-"
                    "лоты (≥3 лет) исключены из базы; итоговый НДФЛ зависит "
                    "от дохода за год целиком",
        },
    }


def risk_passport(session: Session, account_id: int | None = None) -> dict:
    """Портрет риска: волатильность, бета и drawdown по дневным снапшотам +
    структура暴露 (классы, валюты, топ-10, кэш). Ряды появляются по мере
    работы планировщика; до 30 наблюдений метрики недоступны."""
    series = snapshot_series(session, account_id)
    rm = risk_metrics(session, account_id)
    market = {}
    if len(series) >= 30:
        rets = daily_returns(series)
        mc = session.scalar(sa.select(m.Instrument).where(
            m.Instrument.ticker == "MCFTR"))
        rf = 0.15
        if mc:
            b = [(r.date, r.close) for r in session.scalars(
                sa.select(m.PriceDaily)
                .where(m.PriceDaily.instrument_id == mc.id)
                .order_by(m.PriceDaily.date))]
            if len(b) >= 30:
                rf = sum(daily_returns(b)) / len(b) * 252
        market = {
            "available": True,
            "observations": len(series),
            "volatility_pct": round((volatility(rets) or 0) * 100, 2),
            "max_drawdown_pct": round((max_drawdown(series) or 0) * 100, 2),
            "sharpe": (round(s, 2) if (s := sharpe(rets, rf)) is not None
                       else None),
            "twr_pct": round((twr(series) or 0) * 100, 2),
            "beta": rm.get("beta"),
            "tracking_error_pct": rm.get("tracking_error_pct"),
            "rf_pct": round(rf * 100, 1),
        }
    pos = positions(session, account_id=account_id)
    total = sum((D(str(p["value_rub"])) + D(str(p["nkd_rub"])) for p in pos),
                ZERO) or ZERO
    by_kind: dict[str, Decimal] = {}
    by_ccy: dict[str, Decimal] = {}
    for p in pos:
        v = D(str(p["value_rub"])) + D(str(p["nkd_rub"]))
        by_kind[p["kind"]] = by_kind.get(p["kind"], ZERO) + v
        by_ccy[p["currency"].upper()] = by_ccy.get(p["currency"].upper(), ZERO) + v
    cash = sum(cash_by_account(session, account_id).values(), ZERO)
    base = total + cash
    top = pos[:10]
    hhi = sum(float(D(str(p["value_rub"])) / base) ** 2 for p in pos) if base else 0
    return {
        "series": market if market else {"available": False},
        "classes": {k: float(v) for k, v in by_kind.items()},
        "currencies": {k: float(v) for k, v in by_ccy.items()},
        "top10": [{"ticker": p["ticker"],
                   "weight_pct": round(float(D(str(p["value_rub"])) / base) * 100, 2)}
                  for p in top] if base else [],
        "hhi_pct": round(hhi * 100, 1),
        "cash_rub": float(cash),
        "cash_pct": round(float(cash / base) * 100, 1) if base else 0,
        "securities_rub": float(total),
    }


STRESS_PRESETS: tuple[tuple[str, str], ...] = (
    ("2015-08-24", "авг-2015 — «чёрный понедельник», IMOEX −12.8% за день"),
    ("2020-10-19", "окт-2020 — вторая волна ковида, рубль ушёл за 80 ₽/$"),
    ("2022-02-25", "фев-2022 — начало СВО, торги Мосбиржей остановлены"),
)


def stress_tests(session: Session, account_id: int | None = None,
                 dates: list[dt.date] | None = None) -> dict:
    """Стресс-тест «а что если»: текущий набор позиций по ценам кризисной
    даты (последнее закрытие ≤ даты), без продаж и докупок. Облигации и
    валютные бумаги пересчитываются отношением close_then/close_now — курс и
    номинал в валюте учитываются автоматически. Чем глубже история цен
    (sync-prices --backfill), тем раньше даты доступны."""
    pos = positions(session, account_id=account_id)
    bench = benchmark_series(session)
    presets = [(dt.date.fromisoformat(d), label)
               for d, label in STRESS_PRESETS]
    if dates:
        presets = sorted(presets + [(d, f"дата {d.isoformat()}") for d in dates])
    if not pos:
        return {"rows": [{"date": d.isoformat(), "label": lbl,
                          "available": False, "reason": "нет позиций"}
                         for d, lbl in presets]}
    # закрытия по всем позиционным бумагам: последнее ≤ даты и последнее вообще
    iids = {p["instrument_id"] for p in pos}
    hist = {}
    for iid, d, c in session.execute(
            sa.select(m.PriceDaily.instrument_id, m.PriceDaily.date,
                      m.PriceDaily.close).where(
                m.PriceDaily.instrument_id.in_(iids))
            .order_by(m.PriceDaily.date)):
        hist.setdefault(iid, []).append((d, D(str(c))))
    rows = []
    for stress_d, label in presets:
        value_now = value_then = covered = ZERO
        per: list[tuple[str, Decimal]] = []
        for p in pos:
            v = D(str(p["value_rub"]))
            value_now += v                    # база — ВСЕ позиции, не только
            pts = hist.get(p["instrument_id"])# с историей: иначе coverage вечно 100%
            if not pts:
                continue
            close_now = pts[-1][1]
            before = [c for (d, c) in pts if d <= stress_d]
            if not before or close_now <= 0:
                continue
            ratio = before[-1] / close_now
            value_then += v * ratio
            covered += v
            per.append((p["ticker"], float(v * (ratio - 1))))
        bench_chg = None
        if bench:
            b_before = [c for (d, c) in bench if d <= stress_d]
            if b_before and bench[-1][1] > 0:
                bench_chg = float(b_before[-1] / bench[-1][1] - 1) * 100
        coverage = float(covered / value_now * 100) if value_now else 0
        row = {
            "date": stress_d.isoformat(), "label": label,
            "available": coverage >= 50,
            "coverage_pct": round(coverage, 1),
            "bench_change_pct": round(bench_chg, 1) if bench_chg is not None else None,
        }
        if row["available"]:
            chg = value_then - value_now
            row.update({
                "value_now_rub": round(float(value_now), 2),
                "value_then_rub": round(float(value_then), 2),
                "change_rub": round(float(chg), 2),
                "change_pct": round(float(chg / value_now) * 100, 1),
                "worst": [{"ticker": t, "change_rub": round(c, 2)}
                          for t, c in sorted(per, key=lambda x: x[1])[:5]],
            })
        else:
            row["reason"] = ("нет истории цен до этой даты — углубите "
                             "sync-prices --backfill")
        rows.append(row)
    return {"rows": rows}


# ---------------- кризисный бэктест ----------------

def _series(session: Session, iids: set[int]) -> dict[int, list[tuple[dt.date, Decimal]]]:
    out: dict[int, list[tuple[dt.date, Decimal]]] = {}
    for iid, d, c in session.execute(
            sa.select(m.PriceDaily.instrument_id, m.PriceDaily.date,
                      m.PriceDaily.close)
            .where(m.PriceDaily.instrument_id.in_(iids))
            .order_by(m.PriceDaily.date)):
        out.setdefault(iid, []).append((d, D(str(c))))
    return out


def _adjust_splits(pts: list[tuple[dt.date, Decimal]]
                   ) -> list[tuple[dt.date, Decimal]]:
    """Убрать дробления/консолидации из истории цены.

    У OBLG (ETF облигаций) юнит менялся 1000 → 100: без корректировки «цена
    в 2019» в 10 раз выше сегодняшней и бэктест на ковид-2020 рисует ложный
    обвал. Сплит виден как падение за один день в ≥3 раза (реальные обвалы
    IMOEX — не глубже −30%); исторические точки делим на целый множитель."""
    out = list(pts)
    for i in range(1, len(out)):
        prev, cur = out[i - 1][1], out[i][1]
        if prev > 0 and cur > 0 and cur / prev <= D("0.4"):
            f = prev / cur                     # ≈10
            n = round(float(f))
            if n >= 2 and abs(float(f) - n) < 0.4:
                for j in range(i):
                    out[j] = (out[j][0], out[j][1] / D(n))
    return out


def _at(pts: list[tuple[dt.date, Decimal]] | None,
        d: dt.date) -> Decimal | None:
    """Последнее закрытие ≤ d (None, если истории до этой даты нет)."""
    if not pts:
        return None
    prev = None
    for dd, c in pts:
        if dd > d:
            break
        prev = c
    return prev


def crisis_backtest(session: Session, date: dt.date | None = None,
                    preset: str | None = None,
                    account_id: int | None = None) -> dict:
    """«Что было бы, если бы в кризисную дату портфель держали по-другому».

    Сценарий «факт»: ТЕКУЩИЕ бумаги, оценённые по ценам той даты, и что с
    ними стало к сегодня. Сценарий «план»: тот же капитал в ту дату
    раскладывается по весам пресета (All Weather) или IMOEX, покупаются
    классовые прокси (IMOEX-цена, ETF облигаций OBLG, ETF золота GOLD,
    горно-металлургия вместо сырья) и держатся до сегодня. Считаем итог и
    максимальную просадку от этой даты — ответ на «как не так просесть»."""
    today = dt.date.today()
    date = date or dt.date.fromisoformat("2022-02-24")
    pos = [p for p in positions(session, account_id=account_id)]
    if not pos:
        return {"date": date.isoformat(), "available": False,
                "reason": "нет позиций"}
    iids = {p["instrument_id"] for p in pos}
    hist = {k: _adjust_splits(v) for k, v in _series(session, iids).items()}
    capital_then = capital_now = ZERO
    covered = ZERO
    per_name: list[tuple[str, Decimal, Decimal]] = []   # ticker, val_then, val_now
    for p in pos:
        qty = D(str(p["qty"]))
        pts = hist.get(p["instrument_id"])
        now = _at(pts, today)
        then = _at(pts, date)
        if now is None or then is None or now <= 0:
            continue
        v_now, v_then = qty * now, qty * then
        capital_then += v_then
        capital_now += v_now
        covered += v_now
        per_name.append((p["ticker"] or p["figi"], v_then, v_now))
    if capital_then <= 0:
        return {"date": date.isoformat(), "available": False,
                "reason": "нет истории цен до этой даты — углубите "
                          "sync-prices --backfill"}
    # веса цели: пресет или IMOEX
    if preset and preset not in ("__index", "index", "imoex"):
        pdef = P.PRESETS.get(preset)
        if pdef is None:
            return {"date": date.isoformat(), "available": False,
                    "reason": f"unknown preset: {preset}"}
        targets = [(c.label, c.weight, c.bt_proxy or (c.tickers[0] if c.tickers else None))
                   for c in pdef.classes]
        title = pdef.title
    else:
        _latest_index_weights(session, get_settings().index_min_weight_pct, set())
        targets = [("IMOEX", 1.0, ("BENCH", "TQBR"))]
        title = "IMOEX (полный индекс)"
    # прокси классов: инструмент по тикеру
    tick = {}
    for inst in session.scalars(sa.select(m.Instrument)):
        if inst.ticker:
            tick.setdefault(inst.ticker.upper(), inst.id)
    proxy_ids = {t for _, _, t in targets if t}
    proxy_hist = {k: _adjust_splits(v) for k, v in _series(
        session, {tick[t[0]] for t in proxy_ids if t[0] in tick}).items()}
    class_rows, whatif_now, whatif_then = [], ZERO, ZERO
    used_weight = 0.0
    for label, w, proxy in targets:
        iid = tick.get(proxy[0]) if proxy else None
        pts = proxy_hist.get(iid) if iid else None
        then, now = _at(pts, date), _at(pts, today)
        if then is None or now is None:
            class_rows.append({"label": label, "weight_pct": round(w * 100, 2),
                               "proxy": proxy[0] if proxy else None,
                               "available": False})
            continue
        growth = now / then
        whatif_then += capital_then * D(str(w))
        whatif_now += capital_then * D(str(w)) * growth
        used_weight += w
        class_rows.append({
            "label": label, "weight_pct": round(w * 100, 2),
            "proxy": proxy[0], "available": True,
            "change_pct": round(float(growth - 1) * 100, 1),
        })
    # временной ряд (месяц шагом) для просадок
    def _month_points(start: dt.date) -> list[dt.date]:
        out, d = [start], start
        while d < today:
            y, m = d.year, d.month + 1
            if m > 12:
                y, m = y + 1, 1
            d = dt.date(y, m, min(d.day, 28))
            if d < today:
                out.append(d)
        out.append(today)
        return out

    points = _month_points(date)
    series: list[dict] = []
    for d in points:
        act = ZERO
        for p in pos:
            qty = D(str(p["qty"]))
            c = _at(hist.get(p["instrument_id"]), d)
            if c:
                act += qty * c
        wi = ZERO
        for label, w, proxy in targets:
            iid = tick.get(proxy[0]) if proxy else None
            c0 = _at(proxy_hist.get(iid), date) if iid else None
            c = _at(proxy_hist.get(iid), d) if iid else None
            if c0 and c:
                wi += capital_then * D(str(w)) * (c / c0)
        if act > 0:
            series.append({"date": d.isoformat(),
                           "actual_rub": round(float(act)),
                           "whatif_rub": round(float(wi)) if wi > 0 else None})

    def _mdd(vals: list[Decimal]) -> float:
        peak, mdd = ZERO, 0.0
        for v in vals:
            peak = max(peak, v)
            if peak > 0:
                mdd = min(mdd, float(v / peak - 1))
        return round(mdd * 100, 1)

    actual_change = capital_now / capital_then - 1
    whatif_change = whatif_now / whatif_then - 1 if whatif_then > 0 else None
    act_vals = [D(str(r["actual_rub"])) for r in series]
    wi_vals = [D(str(r["whatif_rub"])) for r in series if r["whatif_rub"]]
    best = max(per_name, key=lambda x: (x[2] / x[1] - 1)) if per_name else None
    worst = min(per_name, key=lambda x: (x[2] / x[1] - 1)) if per_name else None
    return {
        "date": date.isoformat(), "available": True, "title": title,
        "coverage_pct": round(float(covered / (capital_now or 1)) * 100, 1),
        "capital_then_rub": round(float(capital_then), 2),
        "actual_now_rub": round(float(capital_now), 2),
        "actual_change_pct": round(float(actual_change) * 100, 1),
        "actual_max_drawdown_pct": _mdd(act_vals),
        "whatif_now_rub": round(float(whatif_now), 2),
        "whatif_change_pct": (round(float(whatif_change) * 100, 1)
                              if whatif_change is not None else None),
        "whatif_max_drawdown_pct": _mdd(wi_vals) if wi_vals else None,
        "whatif_weight_pct": round(used_weight * 100, 1),
        "best": ({"ticker": best[0],
                  "change_pct": round(float(best[2] / best[1] - 1) * 100, 1)}
                 if best else None),
        "worst": ({"ticker": worst[0],
                   "change_pct": round(float(worst[2] / worst[1] - 1) * 100, 1)}
                  if worst else None),
        "classes": class_rows, "series": series,
    }


# ---------------- ИИС-3 ----------------

def iis_page(session: Session) -> dict:
    """Страница ИИС: вычет типа А по годам (лимит 400к), срок договора и
    предупреждения. Даты пополнений — из операций kind=deposit; тип вычета
    берётся из настройки (наbroker не передаёт его)."""
    st = get_settings()
    today = dt.date.today()
    year = today.year
    out = []
    for acc in session.scalars(sa.select(m.Account)
                               .where(m.Account.kind == "iis")):
        dep = list(session.scalars(
            sa.select(m.Operation).where(m.Operation.account_id == acc.id,
                                         m.Operation.kind == "deposit",
                                         m.Operation.payment > 0)
            .order_by(m.Operation.traded_at)))
        wd = list(session.scalars(
            sa.select(m.Operation).where(m.Operation.account_id == acc.id,
                                         m.Operation.kind == "withdraw",
                                         m.Operation.payment < 0)
            .order_by(m.Operation.traded_at)))
        opened = dep[0].traded_at.date() if dep else None
        # ИИС-3 (с 2024): минимальный срок 5 лет; старые договоры — 3 года
        term = 5 if opened and opened.year >= 2024 else 3
        term_end = None
        if opened:
            try:
                term_end = opened.replace(year=opened.year + term)
            except ValueError:                # 29 февраля
                term_end = opened.replace(year=opened.year + term, day=28)
        yearly = []
        for y in sorted({o.traded_at.year for o in dep}, reverse=True):
            contributed = sum((o.payment for o in dep if o.traded_at.year == y),
                              ZERO)
            base = min(contributed, D(400_000))   # лимит вычета на взносы
            yearly.append({
                "year": y, "contributed_rub": float(contributed),
                "deductible_rub": float(base),
                "refund_rub": float(base * D(
                    "0.13" if st.iis_deduction_type == "A" else 0)),
            })
        warnings = []
        if opened is None:
            warnings.append("нет ни одного пополнения — дата открытия неизвестна")
        else:
            if term_end and today > term_end:
                warnings.append(f"минимальный срок {term} лет выдержан "
                                f"({term_end.isoformat()}) — счёт можно закрывать "
                                "без потери льгот")
            elif term_end:
                warnings.append(
                    f"досрочное закрытие до {term_end.isoformat()} "
                    f"(осталось {(term_end - today).days} дн.) потеряет вычеты "
                    "и освободит доход от НДФЛ — нести налог задним числом")
            for o in wd:
                if term_end and o.traded_at.date() < term_end:
                    warnings.append(
                        f"вывод {abs(o.payment):,.0f} ₽ {o.traded_at.date().isoformat()} — "
                        "внутри минимального срока; ФНС может снять вычеты "
                        "за год вывода")
            if not any(y["year"] == year for y in yearly):
                warnings.append(f"в {year} году нет пополнений — вычет за него "
                                f"будет {0 if st.iis_deduction_type == 'A' else 'не нужен (тип B)'}")
        out.append({
            "account_id": acc.id, "name": acc.name, "ext_id": acc.ext_id,
            "status": acc.status,
            "deduction_type": st.iis_deduction_type,
            "opened_at": opened.isoformat() if opened else None,
            "min_term_years": term,
            "term_end": term_end.isoformat() if term_end else None,
            "days_left": (term_end - today).days if term_end and term_end > today else 0,
            "total_contributed_rub": float(sum((o.payment for o in dep), ZERO)),
            "yearly": yearly, "warnings": warnings,
        })
    return {"accounts": out, "year": year,
            "note": "тип А: возврат 13% с пополнений до 400 000 ₽/год (52 000 ₽); "
                    "при ставке 15% — больше. Тип B: доход не облагается НДФЛ, "
                    "но вычет на взносы не положен. Срок ИИС-3, открытого "
                    "в 2024–2026 — 5 лет; более ранних — 3 года."}


# ---------------- tax ----------------

def dividends_of_year(session: Session, year: int,
                      account_id: int | None = None) -> Decimal:
    q = (sa.select(sa.func.sum(m.Operation.payment))
         .where(m.Operation.kind.in_(("dividend", "coupon")),
                sa.extract("year", m.Operation.traded_at) == year))
    if account_id:
        q = q.where(m.Operation.account_id == account_id)
    return Decimal(session.execute(q).scalar() or 0)


def carryforward_map(session: Session) -> dict[str, Decimal]:
    today = dt.date.today()
    out: dict[str, Decimal] = {}
    for l in session.scalars(sa.select(m.LossCarryforward)
                             .where(m.LossCarryforward.expires_year >= today.year,
                                    m.LossCarryforward.amount_left > 0)):
        out[l.base_kind] = out.get(l.base_kind, ZERO) + l.amount_left
    return out


def tax_summary(session: Session, year: int) -> dict:
    """Per-account year summaries (each broker = own tax agent) + totals."""
    brackets = get_settings().tax_brackets
    cf = carryforward_map(session)
    all_matches = matches_of(session)
    per_account = []
    total_tax = ZERO
    total_bases: dict[str, Decimal] = {}
    dividend_total = ZERO
    for acc in accounts_list(session):
        ms = [x for x in all_matches if x.account_id == acc.id]
        if not ms and dividends_of_year(session, year, acc.id) == 0:
            continue
        div = dividends_of_year(session, year, acc.id)
        s = T.year_summary(year, ms, div, brackets, cf)
        dividend_total += s.dividends
        total_tax += s.total_tax
        for k, v in s.bases.items():
            total_bases[k] = total_bases.get(k, ZERO) + v
        per_account.append({
            "account_id": acc.id, "name": acc.name, "kind": acc.kind,
            "bases": {k: float(v) for k, v in s.bases.items()},
            "losses_used": {k: float(v) for k, v in s.losses_used.items()},
            "dividends": float(s.dividends),
            "tax_by_base": {k: float(v) for k, v in s.tax_by_base.items()},
            "total_tax": float(s.total_tax),
        })
    return {
        "year": year,
        "bases": {k: float(v) for k, v in total_bases.items()},
        "dividends": float(dividend_total),
        "total_tax": float(total_tax),
        "accounts": per_account,
    }


def _price_rub_map(session: Session,
                   instrument_ids: set[int]) -> dict[int, Decimal]:
    """Current price per *share* in RUB for each instrument (bonds: % of
    nominal converted to RUB of nominal)."""
    fx = fx_map(session)
    prices = latest_prices(session)
    insts = {i.id: i for i in session.scalars(sa.select(m.Instrument))}
    out: dict[int, Decimal] = {}
    for iid in instrument_ids:
        px = prices.get(iid, (None, None))[0]
        if px is None or iid not in insts:
            continue
        inst = insts[iid]
        rate = fx.get(inst.currency.upper(), D(1))
        if inst.kind == "bond":
            nominal = (inst.bond_params.current_nominal if inst.bond_params
                       and inst.bond_params.current_nominal else inst.nominal) or ZERO
            out[iid] = nominal * px / D(100) * rate
        else:
            out[iid] = px * rate
    return out


def harvest(session: Session, today: dt.date | None = None,
            account_id: int | None = None) -> dict:
    today = today or dt.date.today()
    q = sa.select(m.TaxLot).where(m.TaxLot.qty_left > 0)
    if account_id:
        q = q.where(m.TaxLot.account_id == account_id)
    lots_rows = list(session.scalars(q))
    if not lots_rows:
        return {"candidates": [], "positive_base": 0.0, "realized": {}}
    price_rub = _price_rub_map(session, {l.instrument_id for l in lots_rows})
    insts = {i.id: i for i in session.scalars(sa.select(m.Instrument))}

    lots = _lots_in_current_scale(session, lots_rows)
    matches = [x for x in matches_of(session, account_id)]
    realized = T.realized_by_base(matches, today.year)
    positive_base = realized.get("market", ZERO)
    st = get_settings()
    marginal = D(str(st.tax_brackets[-1][1]))
    cands = T.harvest_candidates(lots, price_rub, positive_base, marginal,
                                 D(str(st.broker_fee_bps)), D(str(st.spread_bps)),
                                 today)
    out = []
    for c in cands:
        lot = lots_rows[c.lot_index] if c.lot_index < len(lots_rows) else None
        inst = insts.get(c.instrument_id)
        out.append({
            "lot_id": lot.id if lot else None,
            "account_id": lot.account_id if lot else None,
            "instrument_id": c.instrument_id,
            "ticker": inst.ticker if inst else None,
            "qty": float(c.qty_open),
            "qty_left": float(lots[c.lot_index].qty_left) if lot else 0,
            "unit_cost": float(c.unit_cost), "price": float(c.price),
            "max_loss_if_sold": float(c.max_loss_if_sold),
            "loss_per_rub_sold": float(c.loss_per_rub_sold),
            "suggested_qty": float(c.suggested_qty),
            "tax_saving_rub": float(c.tax_saving_rub),
            "round_trip_cost_rub": float(c.round_trip_cost_rub),
            "net_gain_rub": float(c.net_gain_rub),
            "ldv_date": c.ldv_date.isoformat(), "ldv_risk": c.ldv_risk,
        })
    return {"candidates": out, "positive_base": float(positive_base),
            "realized": {k: float(v) for k, v in realized.items()}}


def export_tax_declaration(session: Session, year: int) -> pd.DataFrame:
    """Rows for the 3-NDFL supplement (6.03 securities transactions):
    one row per FIFO match + cash dividends, Decimal-safe via object dtype."""
    insts = {i.id: i for i in session.scalars(sa.select(m.Instrument))}
    accs = {a.id: a.name for a in accounts_list(session)}
    ops = {o.id: o for o in session.scalars(
        sa.select(m.Operation).where(m.Operation.kind == "sell"))}
    rows = []
    for r in session.scalars(sa.select(m.FifoMatch).where(m.FifoMatch.year == year)):
        sell = ops.get(r.sell_op_id)
        lot = session.get(m.TaxLot, r.lot_id) if r.lot_id else None
        inst = insts.get(lot.instrument_id) if lot else None
        buy = ops.get(lot.buy_op_id) if lot else None
        rows.append({
            "count": r.id,
            "account": accs.get(r.account_id, ""),
            "emitter_isin": inst.isin if inst else "",
            "emitter_tin": "",   # ИНН эмитента — из справочника ISS, TODO
            "is_traded": 1 if inst and inst.kind in ("share", "bond", "etf") else 0,
            "date_get": buy.traded_at.date().isoformat() if buy else "",
            "date_sell": sell.traded_at.date().isoformat() if sell else "",
            "sell_qty": str(r.qty),
            "sell_proceeds": f"{r.proceeds:.2f}",
            "document_confirm_expenses": "",
            "expenses": f"{r.cost:.2f}",
            "expense_type": 1,  # документально подтверждённые
        })
    for d, p in session.execute(
            sa.select(m.Operation.traded_at, m.Operation.payment)
            .where(m.Operation.kind.in_(("dividend", "coupon")),
                   sa.extract("year", m.Operation.traded_at) == year)):
        rows.append({"count": len(rows) + 1, "account": "",
                     "date_get": "", "date_sell": "",
                     "dividend": f"{p:.2f}"})
    return pd.DataFrame(rows)


def ldv_list(session: Session, today: dt.date | None = None,
             window_days: int = 180,
             account_id: int | None = None) -> list[dict]:
    today = today or dt.date.today()
    insts = {i.id: i for i in session.scalars(sa.select(m.Instrument))}
    accs = {a.id: a.name for a in accounts_list(session)}
    q = (sa.select(m.TaxLot)
         .where(m.TaxLot.qty_left > 0,
                m.TaxLot.ldv_date <= today + dt.timedelta(days=window_days))
         .order_by(m.TaxLot.ldv_date))
    if account_id:
        q = q.where(m.TaxLot.account_id == account_id)
    out = []
    for l in session.scalars(q):
        if l.ldv_date < today:
            continue
        inst = insts.get(l.instrument_id)
        out.append({"lot_id": l.id, "account_id": l.account_id,
                        "account_name": accs.get(l.account_id),
                        "instrument_id": l.instrument_id,
                        "ticker": inst.ticker if inst else None,
                        "qty_left": float(l.qty_left), "unit_cost": float(l.unit_cost),
                        "opened_at": l.opened_at.date().isoformat(),
                        "ldv_date": l.ldv_date.isoformat(),
                        "days_left": (l.ldv_date - today).days})
    return out


# ---------------- index ----------------

def index_page(session: Session, today: dt.date | None = None,
               account_id: int | None = None,
               min_weight_pct: float | None = None) -> dict:
    today = today or dt.date.today()
    last_date, w, targets_pct = _latest_index_weights(session, min_weight_pct)
    if last_date is None:
        return {"error": "no index weights, run sync-index"}

    pos = positions(session, today, account_id)
    values = {p["ticker"]: D(str(p["value_rub"])) + D(str(p["nkd_rub"]))
              for p in pos if p.get("ticker")}
    targets = dict(targets_pct)
    rows = drift(values, targets)
    cov = coverage_of(values, w)

    fx = fx_map(session)
    holdings = []
    prot = ldv_protected(session, today, account_id)
    st = get_settings()
    for p in pos:
        if not p.get("ticker"):
            continue
        holdings.append(Holding(
            ticker=p["ticker"], instrument_id=p["instrument_id"],
            qty=D(str(p["qty"])),
            price_rub=D(str(p["price"])) * fx.get(p["currency"].upper(), D(1)),
            lot=p["lot"], fee_bps=D(str(st.broker_fee_bps)),
            ldv_protected_qty=prot.get(p["instrument_id"], ZERO),
        ))
    cash = sum(cash_by_account(session, account_id).values(), ZERO)
    sec_total = sum(values.values(), ZERO)
    plan = plan_rebalance(holdings, targets, cash_to_invest=cash,
                          drift_threshold=st.rebalance_drift_threshold,
                          total_portfolio_rub=sec_total + cash)
    return {
        "date": last_date.isoformat(),
        "min_weight_pct": (get_settings().index_min_weight_pct
                           if min_weight_pct is None else min_weight_pct),
        "excluded": sorted(_excluded_tickers(session)),
        "weights_pct": {t: round(p * 100, 2) for t, p in targets_pct.items()},
        "rows": [{"ticker": r.ticker, "weight_target": r.weight_target,
                   "weight_actual": r.weight_actual, "abs_diff": r.abs_diff,
                   "rel_diff": None if r.rel_diff == float("inf") else r.rel_diff,
                   "value_rub": float(r.value_rub),
                   "target_value_rub": float(r.target_value_rub)} for r in rows],
        "coverage": cov,
        "risk": risk_metrics(session, account_id),
        "plan": {
            "buys": [{"ticker": a.ticker, "side": a.side, "lots": a.lots, "qty": float(a.qty),
                       "est_value_rub": float(a.est_value_rub),
                       "est_fee_rub": float(a.est_fee_rub), "reason": a.reason}
                  for a in plan.buys],
            "sells": [{"ticker": a.ticker, "side": a.side, "lots": a.lots, "qty": float(a.qty),
                        "est_value_rub": float(a.est_value_rub),
                        "est_fee_rub": float(a.est_fee_rub), "reason": a.reason}
                   for a in plan.sells],
            "leftover_cash_rub": float(plan.leftover_cash_rub),
            "total_fees_rub": float(plan.total_fees_rub),
        },
    }


# ---------------- index constituents & exclusions ----------------

def index_constituents(session: Session, today: dt.date | None = None,
                       account_id: int | None = None,
                       min_weight_pct: float | None = None) -> dict:
    """Весь состав IMOEX с весами: что индекс содержит, что из этого мы держим
    и что оптимизатор берёт в подбор (порог веса + ручные исключения)."""
    today = today or dt.date.today()
    st = get_settings()
    min_w = st.index_min_weight_pct if min_weight_pct is None else min_weight_pct
    excluded = _excluded_tickers(session)
    date, raw, targets = _latest_index_weights(session, min_w, excluded)
    if date is None:
        return {"error": "no index weights, run sync-index"}
    pos = positions(session, today, account_id)
    fx = fx_map(session)
    prices = latest_prices(session)
    by_ticker: dict[str, m.Instrument] = {}
    for inst in session.scalars(sa.select(m.Instrument)
                                .where(m.Instrument.ticker.in_(list(raw)))):
        by_ticker.setdefault(inst.ticker, inst)
    held: dict[str, dict] = {}
    for p in pos:
        if p.get("ticker") in raw:
            h = held.setdefault(p["ticker"], {"qty": 0.0, "value_rub": 0.0})
            h["qty"] += p["qty"]
            h["value_rub"] += p["value_rub"] + p["nkd_rub"]
    sec_total = sum(h["value_rub"] for h in held.values())
    rows = []
    for t, wt in sorted(raw.items(), key=lambda kv: kv[1], reverse=True):
        inst = by_ticker.get(t)
        px_rub = None
        if inst is not None:
            px = prices.get(inst.id, (None, None))[0]
            if px is not None:
                px_rub = float(px) * float(fx.get(inst.currency.upper(), D(1)))
        h = held.get(t, {"qty": 0.0, "value_rub": 0.0})
        rows.append({
            "ticker": t, "name": inst.name if inst else None,
            "kind": inst.kind if inst else None,
            "sector": inst.sector if inst else None,
            "lot": inst.lot if inst else None, "price_rub": px_rub,
            "weight_pct": round(wt, 4),
            "weight_target": targets.get(t),      # None = вне подбора
            "excluded": t in excluded,
            "below_threshold": wt < min_w,
            "in_catalog": inst is not None,
            "qty": h["qty"], "value_rub": round(h["value_rub"], 2),
            "weight_actual": (h["value_rub"] / sec_total) if sec_total else 0.0,
        })
    return {"date": date.isoformat(), "min_weight_pct": min_w,
            "index_weight_sum": round(sum(raw.values()), 2),
            "count": len(rows), "rows": rows}


def list_exclusions(session: Session) -> list[dict]:
    return [{"ticker": e.ticker, "note": e.note,
             "created_at": e.created_at.isoformat()}
            for e in session.scalars(sa.select(m.IndexExclusion)
                                     .order_by(m.IndexExclusion.ticker))]


def add_exclusion(session: Session, ticker: str,
                  note: str | None = None) -> dict:
    t = ticker.strip().upper()
    if not t:
        raise ValueError("пустой тикер")
    if session.get(m.IndexExclusion, t) is None:
        session.add(m.IndexExclusion(ticker=t, note=note))
        session.commit()
    return {"ticker": t, "note": note}


def remove_exclusion(session: Session, ticker: str) -> dict:
    t = ticker.strip().upper()
    e = session.get(m.IndexExclusion, t)
    if e is not None:
        session.delete(e)
        session.commit()
    return {"ticker": t}


# ---------------- optimizer ----------------

def _excluded_tickers(session: Session) -> set[str]:
    return set(session.scalars(sa.select(m.IndexExclusion.ticker)))


def _latest_index_weights(session: Session, min_weight_pct: float | None = None,
                          exclude: set[str] | None = None
                          ) -> tuple[dt.date | None, dict[str, float], dict[str, float]]:
    """(date, raw weights in %, trimmed targets in 0..1) of the latest IMOEX
    snapshot, or (None, {}, {}) if sync-index has not been run.

    `min_weight_pct` (в процентах) отсекает низкоовешенный хвост; `exclude`
    убирает тикеры целиком — их вес ренормируется на остальные бумаги."""
    date = session.scalar(sa.select(sa.func.max(m.IndexWeight.date))
                          .where(m.IndexWeight.index_id == "IMOEX"))
    if not date:
        return None, {}, {}
    raw = {r.ticker: r.weight for r in session.scalars(
        sa.select(m.IndexWeight).where(m.IndexWeight.index_id == "IMOEX",
                                       m.IndexWeight.date == date))}
    st = get_settings()
    floor = st.index_min_weight_pct if min_weight_pct is None else min_weight_pct
    keep = {t: w for t, w in raw.items()
            if w >= floor and t not in (exclude or set())}
    return date, raw, trim_weights(keep, st.index_coverage)


def _optimizer_holdings(session: Session, today: dt.date, pos: list[dict],
                        account_id: int | None) -> tuple[list[Holding], dict, dict]:
    """Holding objects from open positions + instrument/price metadata."""
    fx = fx_map(session)
    st = get_settings()
    prot = ldv_protected(session, today, account_id)
    holdings, meta = [], {}
    for p in pos:
        if not p.get("ticker"):
            continue
        rate = fx.get(p["currency"].upper(), D(1))
        holdings.append(Holding(
            ticker=p["ticker"], instrument_id=p["instrument_id"],
            qty=D(str(p["qty"])), price_rub=D(str(p["price"])) * rate,
            lot=p["lot"] or 1, fee_bps=D(str(st.broker_fee_bps)),
            ldv_protected_qty=prot.get(p["instrument_id"], ZERO),
        ))
        meta[p["ticker"]] = p
    return holdings, meta, fx


def buy_plan(session: Session, amount_rub: float | Decimal | None = None,
             today: dt.date | None = None,
             account_id: int | None = None,
             min_weight_pct: float | None = None,
             strategy: str = "proportional",
             scope: str = "portfolio",
             merge_preferred: bool | None = None,
             dca_months: int = 12,
             extra_excluded: list[str] | None = None) -> dict:
    """Что докупить на сумму `amount_rub` (пополнение), чтобы портфель стал
    ближе к весам IMOEX. Только покупки: newly injected money is spread over
    underweight names, including index constituents not held yet.

    `amount_rub=None` means "use the current free cash".
    `min_weight_pct=None` uses the settings threshold; papers below it and
    manually excluded tickers never get orders (their weight is renormalized).

    strategy: proportional | targeted | clean | dca — см. core/rebalance;
    scope: portfolio (база = все бумаги, текущее поведение) | index (база =
    только индексные имена: неиндексные активы не «размазывают» веса);
    merge_preferred: привилегированные считаются вместе с обычными (SBERP→SBER,
    покупка — в ликвидного члена класса); dca_months: горизонт для dca;
    extra_excluded: временные исключения поверх ручных (ИИ-разбор использует
    их, чтобы применить флаги avoid_now/defer без записи в таблицу исключений)."""
    today = today or dt.date.today()
    st = get_settings()
    min_w = st.index_min_weight_pct if min_weight_pct is None else min_weight_pct
    merge = st.optimizer_merge_preferred if merge_preferred is None else merge_preferred
    excluded = _excluded_tickers(session) | {t.upper() for t in (extra_excluded or [])}
    date, raw_w, targets = _latest_index_weights(session, min_w, excluded)
    if date is None:
        return {"error": "no index weights, run sync-index"}
    pos = positions(session, today, account_id)
    amount = (sum(cash_by_account(session, account_id).values(), ZERO)
              if amount_rub is None else D(str(amount_rub)))
    holdings, meta, fx = _optimizer_holdings(session, today, pos, account_id)

    # constituents we do not hold: price them from the DB so they get orders too
    values = {p["ticker"]: D(str(p["value_rub"])) + D(str(p["nkd_rub"]))
              for p in pos if p.get("ticker")}
    prices = latest_prices(session)
    unknown: list[dict] = []
    missing = [t for t in targets if t not in values]
    if missing:
        by_ticker: dict[str, m.Instrument] = {}
        for inst in session.scalars(sa.select(m.Instrument)
                                    .where(m.Instrument.ticker.in_(missing))):
            by_ticker.setdefault(inst.ticker, inst)
        for t in missing:
            inst = by_ticker.get(t)
            px = prices.get(inst.id, (None, None))[0] if inst else None
            if inst is None or px is None:
                unknown.append({"ticker": t, "weight": round(targets[t] * 100, 2)})
                continue
            rate = fx.get(inst.currency.upper(), D(1))
            holdings.append(Holding(
                ticker=t, instrument_id=inst.id, qty=ZERO, price_rub=px * rate,
                lot=inst.lot or 1, fee_bps=D(str(get_settings().broker_fee_bps))))
            meta[t] = {"instrument_id": inst.id, "ticker": t, "name": inst.name,
                       "kind": inst.kind, "lot": inst.lot,
                       "price": float(px * rate), "value_rub": 0.0,
                       "nkd_rub": 0.0, "sector": inst.sector,
                       "currency": inst.currency, "qty": 0}

    # --- классы акций: SBERP(+…) -> SBER; дыра и цель считаются по классу
    # целиком (в IMOEX SBER и SBERP — отдельные веса, экономически это один эмитент)
    parents = set(raw_w)

    def _cls(t: str) -> str:
        return share_class_of(t, parents) if merge else t

    cls_of = {t: _cls(t) for t in set(values) | {h.ticker for h in holdings}}
    cval: dict[str, Decimal] = {}
    for t, v in values.items():
        c = _cls(t)
        cval[c] = cval.get(c, ZERO) + v
    merged_note = {t: c for t, c in cls_of.items() if t != c and t in values}
    tgt_cls: dict[str, float] = {}
    for t, w in targets.items():
        c = _cls(t)
        tgt_cls[c] = tgt_cls.get(c, 0.0) + w
    raw_cls: dict[str, float] = {}
    for t, w in raw_w.items():
        c = _cls(t)
        raw_cls[c] = raw_cls.get(c, 0.0) + w

    # кому из членов класса направляем покупки: обычный, если торгуется;
    # иначе привилегированная бумага с наименьшей ценой лота (лучше подгонка)
    buy_of: dict[str, str] = {}
    for t in tgt_cls:
        if any(h.ticker == t for h in holdings):
            buy_of[t] = t
        else:
            members = [h.ticker for h in holdings if _cls(h.ticker) == t]
            if members:
                buy_of[t] = min(
                    members,
                    key=lambda k: meta.get(k, {}).get("price", 0)
                    * (meta.get(k, {}).get("lot") or 1))
            else:
                buy_of[t] = t
    tgt_eff = {buy_of[t]: w for t, w in tgt_cls.items()}
    val_eff = {buy_of[t]: cval.get(t, ZERO) for t in tgt_cls}
    alloc_holdings = [h for h in holdings if h.ticker in val_eff]

    # --- периметр: база, от которой считаются цели ---
    if scope == "index":
        sec_total = sum((v for t, v in cval.items() if t in raw_cls), ZERO)
    else:
        sec_total = sum(values.values(), ZERO)
    base = sec_total + amount

    cls_of_buy = {v: k for k, v in buy_of.items()}

    def _buy_order(a, base_: Decimal, val_map: dict[str, Decimal]) -> dict:
        p = meta.get(a.ticker, {})
        v0 = val_map.get(a.ticker, ZERO)
        wb = float(v0 / base_) if base_ > 0 else 0.0
        wa = float((v0 + a.est_value_rub) / base_) if base_ > 0 else 0.0
        return {
            "instrument_id": p.get("instrument_id"), "ticker": a.ticker,
            "name": p.get("name") or a.ticker, "kind": p.get("kind"),
            "sector": p.get("sector"), "lot": p.get("lot"),
            "price_rub": float(a.est_price_rub), "lots": a.lots,
            "qty": float(a.qty), "value_rub": float(a.est_value_rub),
            "fee_rub": float(a.est_fee_rub),
            "weight_before": wb, "weight_after": wa,
            "weight_target": tgt_cls.get(cls_of_buy.get(a.ticker, a.ticker), 0.0),
            "reason": a.reason,
        }

    sells: list[dict] = []
    month_plan: list[dict] = []
    if strategy == "clean":
        # «очистить и собрать»: классы, перегруженные относительно цели больше
        # порога дрейфа, подрезаются продажами (дешёвые лоты раньше, ЛДВ-защита),
        # высвобожденные деньги + пополнение раскладываются по дырам индекса
        thr = D(str(st.rebalance_drift_threshold))
        for c, w in sorted(tgt_cls.items(), key=lambda kv: -kv[1]):
            v = cval.get(c, ZERO)
            target_v = base * D(str(w))
            if target_v <= 0 or v - target_v <= target_v * thr:
                continue
            left = v - target_v
            members = sorted((h for h in holdings if _cls(h.ticker) == c),
                             key=lambda h: h.price_rub * h.lot)
            for h in members:
                lot_value = h.price_rub * h.lot
                if lot_value <= 0 or left <= 0:
                    continue
                n = min(int(h.qty // h.lot), int(left // lot_value))
                if n <= 0:
                    continue
                qty = Decimal(n) * h.lot
                val = qty * h.price_rub
                fee = val * h.fee_bps / Decimal(10000)
                p = meta.get(h.ticker, {})
                sells.append({
                    "instrument_id": p.get("instrument_id"), "ticker": h.ticker,
                    "name": p.get("name") or h.ticker, "lots": n,
                    "qty": float(qty), "value_rub": float(val),
                    "fee_rub": float(fee),
                    # продажа лота моложе 3 лет лишает его льготы ЛДВ
                    "ldv_risk": h.ldv_protected_qty > 0,
                    "reason": f"{c}: вес {float(v / base):.1%} > цели {w:.1%} "
                              f"на {float((v - target_v) / target_v):.0%}",
                })
                left -= val
        cash = amount + sum((D(str(x["value_rub"])) - D(str(x["fee_rub"]))
                             for x in sells), ZERO)
        buys, leftover = allocate_proportional(alloc_holdings, tgt_eff, base,
                                               cash, values=val_eff)
    elif strategy == "dca":
        # регулярное пополнение: amount — месячный взнос, раскладка по лотам
        # на dca_months вперёд; база растёт с каждым месяцем
        buys, leftover = [], amount
        running_val = dict(val_eff)
        running_base = base
        merged_lots: dict[str, int] = {}
        for m_no in range(1, max(1, dca_months) + 1):
            m_buys, m_left = allocate_proportional(
                alloc_holdings, tgt_eff, running_base, amount,
                values=running_val)
            month_plan.append({
                "month": m_no,
                "orders": [_buy_order(o, running_base, running_val)
                           for o in m_buys],
                "spent_rub": float(sum((o.est_value_rub + o.est_fee_rub
                                        for o in m_buys), ZERO)),
            })
            for o in m_buys:
                running_val[o.ticker] = running_val.get(o.ticker, ZERO) \
                    + o.est_value_rub
                running_base += o.est_value_rub + o.est_fee_rub
                merged_lots[o.ticker] = merged_lots.get(o.ticker, 0) + o.lots
            leftover = m_left
            if not m_buys and m_no > 1:
                break          # деньги кончились раньше горизонта
        buys = []
        for h in alloc_holdings:
            n = merged_lots.get(h.ticker)
            if n:
                qty = Decimal(n) * h.lot
                value = h.price_rub * qty
                buys.append(Action(h.ticker, "buy", n, qty, h.price_rub, value,
                                   value * h.fee_bps / Decimal(10000),
                                   "dca-пополнение"))
    else:
        allocator = (allocate_targeted if strategy == "targeted"
                     else allocate_proportional)
        buys, leftover = allocator(alloc_holdings, tgt_eff, base, amount,
                                   values=val_eff)

    orders = [_buy_order(a, base, val_eff) for a in buys]
    spent = sum((D(str(o["value_rub"])) + D(str(o["fee_rub"])) for o in orders),
                ZERO)
    after = dict(val_eff)
    for a in buys:
        after[a.ticker] = after.get(a.ticker, ZERO) + a.est_value_rub

    def _similarity(rows: dict[str, Decimal]) -> float:
        """100 − TV-расстояние (в %) между весами бумаг индекса в портфеле и
        самими весами индекса: 100 = структура совпадает, 0 = общих бумаг нет."""
        tot = sum((v for t, v in rows.items() if t in tgt_eff), ZERO)
        if tot <= 0:
            return 0.0
        tv = sum(abs(float(rows.get(b, ZERO) / tot) - w)
                 for b, w in tgt_eff.items())
        return round(100 - tv * 50, 1)

    after_cls = dict(cval)
    for a in buys:
        cls = cls_of_buy.get(a.ticker, a.ticker)
        after_cls[cls] = after_cls.get(cls, ZERO) + a.est_value_rub
    return {
        "amount_rub": float(amount), "weights_date": date.isoformat(),
        "securities_rub": float(sec_total), "strategy": strategy,
        "scope": scope, "merge_preferred": merge,
        "merged": merged_note,
        "orders": orders, "sells": sells, "months": month_plan,
        "spent_rub": float(spent),
        "fees_rub": float(sum((D(str(o["fee_rub"])) for o in orders), ZERO)),
        "leftover_cash_rub": float(leftover),
        "similarity_before": _similarity(val_eff),
        "similarity_after": _similarity(after),
        "coverage_before": round(coverage_of(cval, raw_cls) * 100, 1),
        "coverage_after": round(coverage_of(after_cls, raw_cls) * 100, 1),
        "min_weight_pct": min_w,
        "excluded": [{"ticker": t, "weight_pct": round(raw_w[t], 2)}
                     for t in sorted(excluded) if t in raw_w],
        "below_threshold": [{"ticker": t, "weight_pct": round(w, 2)}
                            for t, w in sorted(raw_w.items(), key=lambda kv: -kv[1])
                            if w < min_w and t not in excluded],
        "unknown": unknown,
    }


def preset_buy_plan(session: Session, preset: str,
                    amount_rub: float | Decimal | None = None,
                    today: dt.date | None = None,
                    account_id: int | None = None) -> dict:
    """План докупок к весам пресета-стратегии (например All Weather).

    Держимые позиции зачитываются в классы пресета по его match-правилам
    (акции → «Акции», облигации — в длинные/средние ОФЗ по дате погашения),
    поэтому докупаются только недостающие классы. Деньги делятся между
    классами пропорционально недокомпле, покупают репрезентативные инструменты
    класса: ETF по тикеру, ОФЗ — самые ликвидные из bond_catalog."""
    today = today or dt.date.today()
    p = P.PRESETS.get(preset)
    if p is None:
        return {"error": f"unknown preset: {preset}"}
    excluded = _excluded_tickers(session)
    pos = positions(session, today, account_id)
    insts = {}
    for i in session.scalars(sa.select(m.Instrument)):
        if i.ticker:
            insts.setdefault(i.ticker.upper(), i)
    cval: dict[str, Decimal] = {c.label: ZERO for c in p.classes}
    other = ZERO
    for r in pos:
        it = insts.get((r.get("ticker") or "").upper())
        mat = it.bond_params.maturity if (it and it.bond_params) else None
        v = D(str(r["value_rub"])) + D(str(r["nkd_rub"]))
        for c in p.classes:
            bounds = None
            if c.ofz:
                bounds = (today + dt.timedelta(days=int(c.ofz.get("min_years", 0) * 365)),
                          today + dt.timedelta(days=int(c.ofz.get("max_years", 99) * 365)))
            if c.match.hit(r.get("ticker"), r.get("name"), r.get("kind"),
                           bounds=bounds, maturity=mat):
                cval[c.label] += v
                break
        else:
            other += v
    amount = (sum(cash_by_account(session, account_id).values(), ZERO)
              if amount_rub is None else D(str(amount_rub)))
    sec_total = sum((D(str(r["value_rub"])) + D(str(r["nkd_rub"]))
                     for r in pos), ZERO)
    base = sec_total + amount
    targets_map = P.buy_targets(session, preset, today)
    prices = latest_prices(session)
    fx = fx_map(session)
    st = get_settings()
    gaps = {c.label: base * D(str(c.weight)) - cval[c.label] for c in p.classes}
    tot_gap = sum((g for g in gaps.values() if g > 0), ZERO)
    orders: list[dict] = []
    classes_out: list[dict] = []
    unknown: list[dict] = []
    notes: list[str] = []
    for c in p.classes:
        names = [(t, cc, w) for t, cc, w in targets_map.get(c.label, [])
                 if t.upper() not in excluded]
        if not names and (c.ofz or c.tickers):
            notes.append(f"{c.label}: нечем докупать — нет инструментов "
                         f"(каталог ОФЗ пуст? выполните sync-bonds)")
        budget = (amount * gaps[c.label] / tot_gap
                  if tot_gap > 0 and gaps[c.label] > 0 else ZERO)
        cls_holdings, cls_w = [], {}
        for t, _cc, w in names:
            inst = insts.get(t.upper())
            px = prices.get(inst.id, (None, None))[0] if inst else None
            if inst is None or px is None:
                unknown.append({"ticker": t, "class": c.label})
                continue
            if inst.kind == "bond":
                # цена облигации — % от номинала; за лот платят номинал × %/100
                bp = inst.bond_params
                nominal = ((bp.current_nominal if bp and bp.current_nominal
                            else inst.nominal) or ZERO)
                ccy = ((bp.face_currency if bp else None)
                       or inst.currency or "RUB").upper()
                unit = nominal * fx.get(ccy, D(1)) * px / D(100)
            else:
                unit = px * fx.get(inst.currency.upper(), D(1))
            cls_holdings.append(Holding(
                ticker=t, instrument_id=inst.id, qty=ZERO,
                price_rub=unit, lot=inst.lot or 1,
                fee_bps=D(str(st.broker_fee_bps))))
            cls_w[t] = w
        buys: list[Action] = []
        if budget > 0 and cls_holdings:
            buys, _rem = allocate_proportional(cls_holdings, cls_w, budget, budget)
        for a in buys:
            inst = insts[a.ticker.upper()]
            orders.append({
                "instrument_id": inst.id, "ticker": a.ticker,
                "name": inst.name or a.ticker, "kind": inst.kind,
                "class": c.label, "lot": inst.lot,
                "price_rub": float(a.est_price_rub), "lots": a.lots,
                "qty": float(a.qty), "value_rub": float(a.est_value_rub),
                "fee_rub": float(a.est_fee_rub),
                "reason": f"{c.label}: {float(c.weight) * 100:.1f}% цели, "
                          f"держим {float(cval[c.label] / base) * 100:.1f}%",
            })
        classes_out.append({
            "label": c.label, "weight_pct": round(c.weight * 100, 2),
            "current_pct": round(float(cval[c.label] / base) * 100, 2) if base else 0,
            "gap_rub": float(max(gaps[c.label], ZERO)),
            "budget_rub": float(budget),
            "tickers": [t for t, _, _ in names], "note": c.note,
        })
    orders.sort(key=lambda o: -o["value_rub"])
    spent = sum((D(str(o["value_rub"])) + D(str(o["fee_rub"])) for o in orders),
                ZERO)
    return {
        "preset": {"key": p.key, "title": p.title, "note": p.note},
        "classes": classes_out, "orders": orders,
        "amount_rub": float(amount), "securities_rub": float(sec_total),
        "base_rub": float(base), "other_rub": float(other),
        "spent_rub": float(spent),
        "fees_rub": float(sum((D(str(o["fee_rub"])) for o in orders), ZERO)),
        "leftover_cash_rub": float(max(amount - spent, ZERO)),
        "unknown": unknown, "notes": notes,
    }


def optimize_compare(session: Session,
                     amount_rub: float | Decimal | None = None,
                     today: dt.date | None = None,
                     account_id: int | None = None,
                     min_weight_pct: float | None = None) -> dict:
    """Сравнение стратегий докупок на одной сумме: заявок, комиссии, похожесть
    и покрытие после, остаток денег. dca здесь = один месяц (горизонт
    сравнивать некорректно — он показан отдельным режимом)."""
    rows = []
    for strat in ("proportional", "targeted", "clean"):
        p = buy_plan(session, amount_rub, today, account_id, min_weight_pct,
                     strategy=strat)
        if "error" in p:
            return p
        rows.append({
            "strategy": strat,
            "orders": len(p["orders"]) + len(p["sells"]),
            "buys": len(p["orders"]), "sells": len(p["sells"]),
            "fees_rub": round(p["fees_rub"] + sum(s["fee_rub"] for s in p["sells"]), 2),
            "spent_rub": p["spent_rub"],
            "leftover_cash_rub": p["leftover_cash_rub"],
            "similarity_after": p["similarity_after"],
            "coverage_after": p["coverage_after"],
        })
    return {"rows": rows}


def loss_plan(session: Session, target_rub: float | Decimal | None = None,
              today: dt.date | None = None,
              account_id: int | None = None) -> dict:
    """Что продать, чтобы сальдировать убытки года (конец года).

    FIFO-корректно: продаются только старейшие лоты бумаги (core/optimize.py).
    `target_rub` — сколько убытка зафиксировать; по умолчанию = реализованная
    прибыль года по базе ОРЦБ, т.е. полное обнуление налоговой базы.
    """
    today = today or dt.date.today()
    q = sa.select(m.TaxLot).where(m.TaxLot.qty_left > 0)
    if account_id:
        q = q.where(m.TaxLot.account_id == account_id)
    lots_rows = list(session.scalars(q))
    realized = T.realized_by_base(matches_of(session, account_id), today.year)
    market_base = realized.get("market", ZERO)
    st = get_settings()
    target = (max(market_base, ZERO) if target_rub is None else D(str(target_rub)))
    lots = _lots_in_current_scale(session, lots_rows)
    price_rub = _price_rub_map(session, {l.instrument_id for l in lots_rows})
    insts = {i.id: i for i in session.scalars(sa.select(m.Instrument))}
    accs = {a.id: a.name for a in accounts_list(session)}
    lot_sizes = {i.id: (i.lot or 1) for i in insts.values()}
    orders = harvest_orders(lots, price_rub, lot_sizes, target,
                            D(str(st.tax_brackets[-1][1])), D(str(st.broker_fee_bps)),
                            today)
    where: dict[int, set[str]] = {}
    for l in lots_rows:
        where.setdefault(l.instrument_id, set()).add(accs.get(l.account_id, ""))

    rows, total_loss = [], ZERO
    tax_before = T.apply_brackets(max(market_base, ZERO), st.tax_brackets)
    for o in orders:
        inst = insts.get(o.instrument_id)
        loss = -o.pnl                      # positive: loss locked by the sale
        total_loss += loss
        rows.append({
            "instrument_id": o.instrument_id,
            "ticker": inst.ticker if inst else None,
            "name": inst.name if inst else "", "kind": inst.kind if inst else None,
            "accounts": sorted(where.get(o.instrument_id, [])),
            "qty": float(o.qty), "lot": lot_sizes.get(o.instrument_id, 1),
            "price_rub": float(o.price), "proceeds_rub": float(o.proceeds),
            "loss_rub": float(loss), "tax_saving_rub": float(o.tax_saving),
            "fee_rub": float(o.fee), "lots_sold": o.lots_sold,
            "ldv_risk": o.ldv_risk,
            "ldv_date": o.ldv_date.isoformat() if o.ldv_date else None,
            "min_lot": o.min_lot,
        })
    tax_after = T.apply_brackets(max(market_base - total_loss, ZERO), st.tax_brackets)
    # rows show the saving they actually produce: brackets cap it at the base,
    # so scale marginal savings proportionally when the plan overshoots the base
    real = tax_before - tax_after
    claimed = sum((o.tax_saving for o in orders), ZERO)
    scale = real / claimed if claimed > 0 and real < claimed else D(1)
    for r, o in zip(rows, orders):
        r["tax_saving_rub"] = float(o.tax_saving * scale)
    rows.sort(key=lambda r: -r["tax_saving_rub"])
    notes = []
    if market_base > 0:
        notes.append(f"Реализованная прибыль {today.year} по базе ОРЦБ: "
                     f"{market_base:,.0f} ₽ — она уменьшится до {market_base - total_loss:,.0f} ₽.")
    else:
        notes.append(f"Реализованной прибыли {today.year} по базе ОРЦБ нет: налог этого "
                     "года не изменится, убыток переносится на будущие периоды "
                     "(п. 6 ст. 210 НК, до 10 лет).")
    notes.append("Дивиденды — отдельная налоговая база (ст. 224 п. 2 НК, обособленный "
                 "учёт): убытками от продажи бумаг они не уменьшаются.")
    if any(r["ldv_risk"] for r in rows):
        notes.append("Часть лотов не выдержала 3 года — продажа раньше даты ЛДВ "
                     "лишает освобождения по ним (см. дату в колонке ЛДВ).")
    if any(r["min_lot"] for r in rows):
        notes.append("Минимальный лот: остаток цели меньше одного лота — продан целый лот "
                     "(на бирже торгуются лотами).")
    notes.append("FIFO: продажа всегда задевает старейшие лоты бумаги; если старый лот "
                 "в прибыли, он уходит вместе с убыточными. Wash-sale правила в РФ нет — "
                 "обратно можно купить в тот же день, потери только комиссия и спред.")
    return {
        "year": today.year, "market_base": float(market_base),
        "target_loss_rub": float(target), "total_loss_rub": float(total_loss),
        "tax_before_rub": float(tax_before), "tax_after_rub": float(tax_after),
        "tax_saving_rub": float(tax_before - tax_after),
        "proceeds_rub": float(sum((D(str(r["proceeds_rub"])) for r in rows), ZERO)),
        "fees_rub": float(sum((D(str(r["fee_rub"])) for r in rows), ZERO)),
        "carry_forward_rub": float(max(total_loss - max(market_base, ZERO), ZERO)),
        "realized": {k: float(v) for k, v in realized.items()},
        "orders": rows, "notes": notes,
    }


# ---------------- calendar & bonds ----------------

def calendar(session: Session, today: dt.date | None = None) -> dict:
    """Ближайшие события: ЛДВ/оферты/декабрь из таблицы событий + купоны и
    дивиденды из расписаний. Возвращает человекочитаемые text и прогноз
    выплат (₽ на 30/90/365 дней по держимым количествам)."""
    today = today or dt.date.today()
    insts = {i.id: i for i in session.scalars(sa.select(m.Instrument))}
    qtys = held_qty_map(session)
    name_of = {iid: (i.ticker or i.figi) for iid, i in insts.items()}
    lot_instrument = {l.id: l.instrument_id
                      for l in session.scalars(sa.select(m.TaxLot))}
    out: list[dict] = []

    def add(kind, due, status, payload: dict, text: str, iid=None, amount=0.0):
        out.append({"kind": kind,
                    "due_at": due.isoformat() if due else None,
                    "status": status, "ticker": name_of.get(iid) if iid else None,
                    "text": text,
                    "amount_rub": round(amount, 2),
                    "payload": str(payload)})

    for e in session.scalars(sa.select(m.Event).where(
            m.Event.due_at >= today).order_by(m.Event.due_at)):
        if e.kind in ("coupon", "dividend"):
            continue        # дублируем расписание выплат — берём из таблиц
        try:
            pl = json.loads(e.payload_json or "{}")
        except ValueError:
            pl = {}
        if e.kind == "ldv":
            iid = lot_instrument.get(pl.get("lot_id"))
            acc = str(pl.get("account") or "")
            days = (e.due_at - today).days if e.due_at else None
            add("ldv", e.due_at, e.status, pl,
                f"{name_of.get(iid, '?')} · лоту исполняется 3 года "
                f"{days} дн. · счёт {acc} · до этой даты продажа теряет льготу",
                iid=iid)
        elif e.kind == "offer":
            iid = pl.get("instrument_id")
            add("offer", e.due_at, e.status, pl,
                f"{name_of.get(iid, '?')} · дата оферты — решить, выкупать ли",
                iid=iid)
        elif e.kind == "december":
            add("december", e.due_at, e.status, pl,
                "зафиксировать убытки до конца года (помнить про T+1)")
        else:
            parts = []
            for k, v in pl.items():
                if k == "instrument_id" and v in name_of:
                    parts.append(name_of[v])
                elif k == "account":
                    parts.append(f"счёт {v}")
                else:
                    parts.append(f"{k}={v}")
            add(e.kind, e.due_at, e.status, pl, " · ".join(parts) or e.kind)

    for c in session.scalars(sa.select(m.BondCoupon).where(
            m.BondCoupon.pay_date >= today).order_by(m.BondCoupon.pay_date)):
        qty = qtys.get(c.instrument_id, ZERO)
        total = float(c.amount * qty) if qty > 0 else 0.0
        add("coupon", c.pay_date, "open",
            {"instrument_id": c.instrument_id, "amount_per_bond": float(c.amount)},
            f"{name_of.get(c.instrument_id, '?')} · купон {float(c.amount):.2f} ₽/бонд"
            + (f" · по вашей позиции ≈ {total:,.0f} ₽" if qty > 0 else ""),
            iid=c.instrument_id, amount=total)
    for d in session.scalars(sa.select(m.Dividend).where(
            m.Dividend.record_date >= today).order_by(m.Dividend.record_date)):
        qty = qtys.get(d.instrument_id, ZERO)
        total = float(d.per_share * qty) if qty > 0 else 0.0
        add("dividend", d.record_date, "open",
            {"instrument_id": d.instrument_id, "per_share": float(d.per_share)},
            f"{name_of.get(d.instrument_id, '?')} · дивиденд {float(d.per_share):.2f} ₽/акция"
            + (f" · по вашей позиции ≈ {total:,.0f} ₽" if qty > 0 else ""),
            iid=d.instrument_id, amount=total)

    out.sort(key=lambda r: r["due_at"] or "9999")
    expected = {}
    for label, days in (("30", 30), ("90", 90), ("365", 365)):
        until = today + dt.timedelta(days=days)
        expected[label] = round(sum(
            r["amount_rub"] for r in out
            if r["kind"] in ("coupon", "dividend") and r["due_at"]
            and dt.date.fromisoformat(r["due_at"]) <= until), 2)
    return {"events": out, "expected_payments_rub": expected}


def bonds_page(session: Session, today: dt.date | None = None,
               account_id: int | None = None) -> list[dict]:
    today = today or dt.date.today()
    out = []
    qtys = held_qty_map(session, account_id)
    prices = latest_prices(session)
    fx = fx_map(session)
    for inst in session.scalars(sa.select(m.Instrument).where(m.Instrument.kind == "bond")):
        qty = qtys.get(inst.id, ZERO)
        if qty <= 0:
            continue
        bp = inst.bond_params
        if not bp:
            continue
        nominal = bp.current_nominal or inst.nominal or ZERO
        # «валютные» выпуски: номинал в валюте, расчёты в рублях по курсу ЦБ
        ccy = (bp.face_currency or inst.currency or "RUB").upper()
        fx_rate = fx.get(ccy, D(1)) if ccy != "RUB" else D(1)
        nominal_rub = nominal * fx_rate
        px, _ = prices.get(inst.id, (ZERO, None))
        sched = sorted((c.pay_date, c.amount) for c in session.scalars(
            sa.select(m.BondCoupon).where(m.BondCoupon.instrument_id == inst.id)))
        nkd = B.accrued_from_schedule(sched, today) if sched else ZERO
        # НКД брокера (уже в рублях) точнее расписания-прогноза
        if bp.aci_value and bp.aci_date and abs((today - bp.aci_date).days) <= 10:
            nkd = bp.aci_value
        dirty = nominal_rub * px / D(100) + nkd
        # денежные потоки в рублях: купоны (₽ или ₽-эквивалент от НКД) +
        # погашение номинала по текущему курсу
        cfs = [(d, amt) for d, amt in sched if d > today]
        if bp.maturity:
            cfs.append((bp.maturity, nominal_rub))
        y = B.ytm(cfs, dirty, today) if cfs else None
        mac = B.macaulay_duration(cfs, y, today) if cfs and y is not None else None
        out.append({
            "instrument_id": inst.id, "ticker": inst.ticker, "figi": inst.figi,
            "qty": float(qty), "price_pct": float(px), "nominal": float(nominal),
            "nominal_rub": float(nominal_rub),
            "face_currency": ccy if ccy != "RUB" else None,
            "nkd": float(nkd), "dirty_price": float(dirty),
            "ytm": y, "ytm_after_tax": B.ytm_after_tax(y),
            "duration": mac, "modified_duration": B.modified_duration(mac, y or 0.0),
            "maturity": bp.maturity.isoformat() if bp.maturity else None,
            "offer_date": bp.offer_date.isoformat() if bp.offer_date else None,
            "value_rub": float(qty * (nominal_rub * px / D(100) + nkd)),
        })
    return out


# Типы для фильтра поиска облигаций.
BOND_KINDS = ("any", "ofz", "corporate", "replaced", "subordinated")


def bond_search(session: Session, *, q: str | None = None,
                kind: str = "any", min_rating: str | None = None,
                max_maturity_years: float | None = None,
                currency: str | None = None,
                floating: str = "any",          # any|yes|no
                perpetual: str = "any",          # any|yes|no
                sort: str = "rating",            # rating|maturity|size|name
                limit: int = 200,
                today: dt.date | None = None) -> dict:
    """Поиск по всему каталогу облигаций (bond_catalog). Примеры: «простые
    ААА» (min_rating=AAA, floating=no, perpetual=no), «замещающие» (kind=
    replaced). min_rating — нижняя граница рейтинга (AAA/AA/A/BBB…); бумаги
    вообще без рейтинга при заданном min_rating отсекаются."""
    today = today or dt.date.today()
    if session.scalar(sa.select(sa.func.count()).select_from(m.BondCatalog)) == 0:
        return {"rows": [], "total": 0, "synced": False,
                "error": "каталог пуст — выполните sync-bonds"}
    stmt = sa.select(m.BondCatalog).where(m.BondCatalog.tradable.is_(True))
    if kind == "ofz":
        stmt = stmt.where(m.BondCatalog.class_code == "TQOB")
    elif kind == "corporate":
        stmt = stmt.where(m.BondCatalog.class_code != "TQOB",
                          m.BondCatalog.replaced.is_(False))
    elif kind == "replaced":
        stmt = stmt.where(m.BondCatalog.replaced.is_(True))
    elif kind == "subordinated":
        stmt = stmt.where(m.BondCatalog.subordinated.is_(True))
    if min_rating:
        rank = B.rating_rank(min_rating)
        if rank is not None:
            stmt = stmt.where(m.BondCatalog.rating_rank.is_not(None),
                              m.BondCatalog.rating_rank >= rank)
    if currency:
        stmt = stmt.where(m.BondCatalog.currency == currency.upper())
    if floating == "no":
        stmt = stmt.where(m.BondCatalog.floating.is_(False))
    elif floating == "yes":
        stmt = stmt.where(m.BondCatalog.floating.is_(True))
    if perpetual == "no":
        stmt = stmt.where(m.BondCatalog.perpetual.is_(False))
    elif perpetual == "yes":
        stmt = stmt.where(m.BondCatalog.perpetual.is_(True))
    if max_maturity_years is not None:
        horizon = today + dt.timedelta(days=int(max_maturity_years * 365))
        stmt = stmt.where(m.BondCatalog.maturity.is_not(None),
                          m.BondCatalog.maturity <= horizon)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(sa.or_(m.BondCatalog.name.ilike(like),
                                 m.BondCatalog.ticker.ilike(like),
                                 m.BondCatalog.isin.ilike(like)))
    order = {"rating": (m.BondCatalog.rating_rank.is_(None),
                        m.BondCatalog.rating_rank.desc(),
                        m.BondCatalog.maturity),
             "maturity": (m.BondCatalog.maturity, ),
             "size": (m.BondCatalog.issue_size.desc(), ),
             "name": (m.BondCatalog.name, )}.get(sort, (m.BondCatalog.name, ))
    held_figi = set()
    for row in session.execute(sa.select(m.Instrument.figi).where(
            m.Instrument.kind == "bond")).all():
        held_figi.add(row[0])
    rows, total = [], 0
    for c in session.scalars(stmt.order_by(*order)):
        total += 1
        if len(rows) >= limit:
            continue
        rows.append({
            "figi": c.figi, "isin": c.isin, "ticker": c.ticker, "name": c.name,
            "kind": "ofz" if c.class_code == "TQOB" else (
                "replaced" if c.replaced else "corporate"),
            "currency": c.currency, "lot": c.lot,
            "nominal": float(c.nominal) if c.nominal is not None else None,
            "maturity": c.maturity.isoformat() if c.maturity else None,
            "coupon_per_year": c.coupon_per_year,
            "floating": c.floating, "perpetual": c.perpetual,
            "subordinated": c.subordinated, "replaced": c.replaced,
            "qual_only": c.qual_only, "liquidity": c.liquidity,
            "rating": c.rating_level, "rating_agency": c.rating_agency,
            "rating_date": c.rating_date.isoformat() if c.rating_date else None,
            "issue_size": c.issue_size,
            "held": c.figi in held_figi,
        })
    return {"rows": rows, "total": total, "synced": True}
