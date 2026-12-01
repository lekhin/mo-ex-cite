"""M6: параметры облигаций из MOEX ISS + НКД/купоны из GetAccruedInterests."""
import datetime as dt
import itertools
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from app.core import models as m
from app.db import SessionLocal, init_db
from app.service import bonds_page, calendar, held_qty_map
from app.sync import jobs
from app.sync.demo import seed

TODAY = dt.date(2026, 11, 27)


@pytest.fixture()
def session():
    init_db()
    with SessionLocal() as s:
        seed(s, force=True, today=TODAY)
        yield s


class FakeTInvest:
    """Заглушка T-API: история НКД с регулярными сбросами (= выплаты купонов)."""

    def __init__(self, series):
        self._series = series

    def get_accrued_interests(self, figi):
        return self._series

    def close(self):
        pass


def _aci_series(start, coupon, period, n_periods, nominal=D(1000)):
    """Ежедневный НКД: растёт линейно до coupon, в дату выплаты обнуляется."""
    rows, step = [], coupon / period
    for p in range(n_periods):
        for k in range(period):
            day = start + dt.timedelta(days=p * period + k)
            rows.append({"date": day, "value": (step * k), "nominal": nominal})
        rows.append({"date": start + dt.timedelta(days=(p + 1) * period),
                     "value": D(0), "nominal": nominal})
    return rows


def _bond(session, ticker="RU000TEST0", figi="TCS00TEST0", ccy=None, nominal=D(1000)):
    inst = m.Instrument(figi=figi, ticker=ticker, kind="bond", lot=1, currency="RUB",
                        nominal=D(1000), name=ticker)
    session.add(inst)
    session.flush()
    session.add(m.BondParams(instrument_id=inst.id, current_nominal=nominal,
                             face_currency=ccy))
    acc = session.scalars(sa.select(m.Account)).first()
    session.add(m.Operation(
        account_id=acc.id, instrument_id=inst.id, kind="buy",
        traded_at=dt.datetime.combine(TODAY, dt.time()), qty=D(10), price=D(990),
        payment=D(-9900), currency="RUB", commission=D(0), dedupe_hash=ticker,
        raw_json="{}"))
    session.commit()
    return inst


def test_sync_bond_aci_derives_coupons(session):
    inst = _bond(session)
    series = _aci_series(TODAY - dt.timedelta(days=364), D(40), 91, 4)
    n = jobs.sync_bond_aci(session, FakeTInvest(series), horizon_days=400)
    assert n >= 1                                  # наша бумага + демо-облигация
    bp = session.get(m.BondParams, inst.id)
    assert bp.coupon_interval_days == 91
    assert bp.aci_date and bp.aci_value is not None

    pays = sorted((c.pay_date, c.amount) for c in session.scalars(
        sa.select(m.BondCoupon).where(m.BondCoupon.instrument_id == inst.id)))
    assert pays, "история купонов должна восстановиться из сбросов НКД"
    assert all(abs(a - D(40)) < D("0.5") for _, a in pays)
    # прошлые выплаты + прогноз на горизонте: купоны идут равным шагом
    gaps = {(b[0] - a[0]).days for a, b in itertools.pairwise(pays)}
    assert gaps and max(gaps) <= 92
    assert pays[-1][0] > TODAY


def test_sync_bond_aci_skips_unheld(session):
    _bond(session)
    assert jobs.sync_bond_aci(session, FakeTInvest([])) == 0


def test_bonds_page_prefers_broker_aci(session):
    inst = _bond(session)
    bp = session.get(m.BondParams, inst.id)
    bp.aci_value, bp.aci_date = D("12.34"), TODAY
    bp.maturity = TODAY + dt.timedelta(days=365)
    session.commit()
    row = next(r for r in bonds_page(session, today=TODAY)
               if r["instrument_id"] == inst.id)
    assert row["nkd"] == pytest.approx(12.34)
    assert row["dirty_price"] > row["nominal_rub"] * row["price_pct"] / 100


def test_bonds_page_converts_currency_nominal(session):
    inst = _bond(session, ticker="RU000USD00", figi="TCS00USD00", ccy="USD")
    rate = session.get(m.FxRate, (TODAY, "USD"))
    if rate:
        rate.rate_rub = D(80)
    else:
        session.add(m.FxRate(date=TODAY, currency="USD", rate_rub=D(80)))
    session.commit()
    row = next(r for r in bonds_page(session, today=TODAY)
               if r["instrument_id"] == inst.id)
    assert row["nominal"] == pytest.approx(1000)      # номинал в валюте
    assert row["nominal_rub"] == pytest.approx(80000)  # ₽-эквивалент для оценки
    assert row["face_currency"] == "USD"


def test_held_qty_map_prefers_broker_positions(session):
    """Погашенные облигации: в операциях они остаются «купленными», остаток
    берём из снимка счёта."""
    inst = _bond(session)
    snap = m.Snapshot(account_id=inst and session.scalars(sa.select(m.Account)).first().id,
                      date=TODAY, total_rub=D(1000), cash_rub=D(0), securities_rub=D(1000))
    session.add(snap)
    session.flush()
    session.add(m.PositionSnapshot(snapshot_id=snap.id, instrument_id=inst.id,
                                   qty=D(4), price=D(990), value_rub=D(3960)))
    session.commit()
    qtys = held_qty_map(session)
    assert qtys[inst.id] == D(4)        # не 10 из операций

    # бумаги, которой нет в снимке (полностью погашена), в остатках не будет
    gone = _bond(session, ticker="RU000GONE0", figi="TCS00GONE0")
    assert held_qty_map(session).get(gone.id) is None


def test_calendar_events_are_readable(session):
    inst = _bond(session)
    session.add(m.BondCoupon(instrument_id=inst.id, pay_date=TODAY + dt.timedelta(days=10),
                             amount=D(40)))
    session.commit()
    cal = calendar(session, today=TODAY)
    ev = next(e for e in cal["events"] if e["kind"] == "coupon" and e["ticker"] == "RU000TEST0")
    assert "купоном" not in ev["text"] and "купон 40.00" in ev["text"]
    assert "{" not in ev["text"]              # не сырой JSON
    assert ev["amount_rub"] == pytest.approx(400)   # 10 бумаг x 40
    assert cal["expected_payments_rub"]["30"] >= 400
