"""Job implementations. Each job is idempotent and can be called from CLI,
APScheduler or tests."""
from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import json
import logging
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import bonds as B
from app.core import models as m
from app.core.fifo import Op, build_fifo
from app.providers.tinvest import TInvestRest, quotation_dec

log = logging.getLogger("app.sync")

ZERO = Decimal(0)

# T-Invest operation kind -> our kind. The REST cursor API sends enum names
# like OPERATION_TYPE_BROKER_FEE; _normalize_op strips the prefix first.
# "transfer" resolves to deposit/withdraw by the sign of payment at runtime.
KIND_MAP = {
    "buy": "buy", "currency_buy": "buy", "buy_margin": "buy",
    "buy_card": "deposit", "delivery_buy": "buy",
    "input_securities": "buy",          # paper transferred in: basis unknown (0)
    "sell": "sell", "currency_sell": "sell", "sell_for_short": "sell",
    "sell_margin": "sell", "delivery_sell": "sell", "sell_card": "withdraw",
    "option_expiration": "sell",        # expired option: close with 0 proceeds
    "output_securities": "sell",        # paper transferred out
    "margin_lending_out": "withdraw", "margin_lending_in": "deposit",
    "dividend": "dividend", "div_ext": "dividend", "dividend_transfer": "dividend",
    "coupon": "coupon", "pay_coupon": "coupon",
    "part_repay": "amortization", "repay": "amortization",
    "bond_repayment": "amortization", "bond_repayment_full": "amortization",
    "pay_tax": "tax", "return_tax": "tax",
    "tax": "tax", "tax_correction": "tax", "tax_progressive": "tax",
    "tax_correction_progressive": "tax", "bond_tax": "tax",
    "bond_tax_progressive": "tax", "benefit_tax": "tax",
    "benefit_tax_progressive": "tax", "tax_correction_coupon": "tax",
    "dividend_tax": "tax",
    "tax_repo": "tax", "tax_repo_hold": "tax", "tax_repo_refund": "tax",
    "tax_repo_progressive": "tax", "tax_repo_hold_progressive": "tax",
    "tax_repo_refund_progressive": "tax",
    "broker_commission": "fee", "etf_commission": "fee",
    "repo_maintenance_fee": "fee", "broker_fee": "fee", "margin_fee": "fee",
    "service_fee": "fee", "pay_service_fee": "fee", "cash_fee": "fee",
    "out_fee": "fee", "out_stamp_duty": "fee", "advice_fee": "fee",
    "track_mfee": "fee", "track_pfee": "fee", "success_fee": "fee",
    "overnight": "fee", "over_com": "fee", "output_penalty": "fee",
    # cash movements
    "input": "deposit", "output": "withdraw",
    "cash_in": "deposit", "cash_out": "withdraw",
    "input_swift": "deposit", "output_swift": "withdraw",
    "input_acquiring": "deposit", "output_acquiring": "withdraw",
    "trans_iis_bs": "transfer", "trans_bs_bs": "transfer",
    "inp_multi": "transfer", "out_multi": "transfer",
    "payment": "payment", "over_income": "payment",
    # futures variation margin & misc: no portfolio meaning
    "copy_margin_to_tsi": "other", "copy_tsi_margin": "other",
    "accruing_varmargin": "other", "writing_off_varmargin": "other",
    "over_placement": "other",
}

BACKFILL_WINDOW_DAYS = 300  # API limits the requested period; stay safe


def ensure_user(session: Session) -> m.User:
    user = session.scalar(sa.select(m.User).limit(1))
    if user is None:
        user = m.User()
        session.add(user)
        session.flush()
    return user


# ---------------- instruments ----------------

def ensure_instrument(session: Session, client: TInvestRest | None,
                      info: dict) -> m.Instrument:
    """info: raw instrument dict from the API (any catalog kind) or a minimal
    {'figi': ...} to fetch."""
    figi = info.get("figi") or ""
    inst = session.scalar(sa.select(m.Instrument).where(m.Instrument.figi == figi))
    if inst and (len(info) > 2 or client is None):
        return inst
    if len(info) <= 2 and client and figi:
        kind_guess = info.get("kind") or "share"
        try:
            info = client.get_catalog(kind_guess, {"figi": figi})
        except Exception:  # instrument may be delisted
            pass
    if inst is None:
        inst = m.Instrument(figi=figi)
        session.add(inst)
    inst.uid = info.get("uid") or info.get("positionUid") or inst.uid
    inst.isin = info.get("isin") or inst.isin
    inst.ticker = (info.get("ticker") or inst.ticker or "").upper() or None
    inst.class_code = info.get("classCode") or inst.class_code
    inst.kind = _map_instr_kind(info.get("kind"))
    inst.currency = info.get("currency") or inst.currency or "RUB"
    inst.lot = int(info.get("lot") or inst.lot or 1)
    nominal = info.get("nominal")
    if nominal is not None:
        inst.nominal = quotation_dec(nominal)
    inst.name = info.get("name") or inst.name or ""
    session.flush()

    if inst.kind == "bond":
        bp = session.get(m.BondParams, inst.id)
        if bp is None:
            bp = m.BondParams(instrument_id=inst.id)
            session.add(bp)

        def _date(raw):  # ISO date from any API shape; None if unparsable
            try:
                return dt.date.fromisoformat(str(raw)[:10])
            except (TypeError, ValueError):
                return None

        bp.maturity = _date(info.get("maturityDate")) or bp.maturity
        bp.offer_date = _date(info.get("offerDate")) or bp.offer_date
        bp.coupon_kind = info.get("couponType") or bp.coupon_kind
        bp.current_nominal = inst.nominal if inst.nominal else bp.current_nominal
    return inst


def _map_instr_kind(raw: str | None) -> str:
    raw = (raw or "").lower()
    if "bond" in raw:
        return "bond"
    if "etf" in raw:
        return "etf"
    if "currency" in raw:
        return "currency"
    if "share" in raw:
        return "share"
    return "other"


# ---------------- accounts ----------------

def sync_accounts(session: Session, client: TInvestRest, user: m.User) -> list[m.Account]:
    existing = {a.ext_id: a for a in session.scalars(sa.select(m.Account))}
    out = []
    for acc in client.get_accounts():
        ext = str(acc["id"])
        a = existing.get(ext)
        if a is None:
            a = m.Account(user_id=user.id, ext_id=ext)
            session.add(a)
        a.name = acc.get("name") or a.name
        # REST sends ACCOUNT_STATUS_OPEN / _CLOSED; scheduler filters status="opened"
        status = str(acc.get("status") or "").upper()
        a.status = "closed" if "CLOSED" in status else "opened"
        acc_type = str(acc.get("type", "")).upper()   # ACCOUNT_TYPE_TINKOFF_IIS, _DFA...
        a.kind = ("iis" if ("IIS" in acc_type or "иис" in (a.name or "").lower())
                  else "other" if "DFA" in acc_type
                  else "broker")
        out.append(a)
    session.flush()  # assign ids to new accounts before referencing them
    for a in out:
        if session.get(m.SyncState, a.id) is None:
            session.add(m.SyncState(account_id=a.id))
    session.flush()
    return out


# ---------------- operations ----------------

def op_dedupe_hash(account_ext_id: str, figi: str, kind: str, traded_at: dt.datetime,
                   qty: Decimal, payment: Decimal, currency: str) -> str:
    payload = "|".join([account_ext_id, figi, kind, traded_at.isoformat(),
                        str(qty), str(payment), currency])
    return hashlib.sha256(payload.encode()).hexdigest()


def _normalize_op(raw: dict, account: m.Account) -> dict | None:
    kind_raw = str(raw.get("instrumentType", "")).lower()
    type_ = str(raw.get("type") or raw.get("operationType") or kind_raw)
    type_ = type_.removeprefix("OPERATION_TYPE_").lower()
    kind = KIND_MAP.get(type_, "other")
    if kind == "other":
        return None
    # отменённые/неисполненные заявки приходят с payment>0 («возврат») —
    # в кассе и в FIFO их быть не должно (иначе лоты с отрицательной
    # себестоимостью); в cursor API исполненные — OPERATION_STATE_EXECUTED
    if str(raw.get("state") or "") not in ("", "OPERATION_STATE_EXECUTED",
                                           "OPERATION_STATE_COMPLETED"):
        return None
    traded_at = raw.get("tradedAt") or raw.get("date")
    if not traded_at:
        return None
    ts = dt.datetime.fromisoformat(traded_at).astimezone(dt.UTC)
    q = raw.get("quantity")
    if isinstance(q, dict):                     # legacy Quotation shape
        qty = abs(quotation_dec(q))
    else:                                       # cursor API: plain string
        qty = abs(Decimal(str(q or 0)))
    if qty == 0:
        qty = abs(Decimal(str(raw.get("quantityDone") or 0)))
    payment = quotation_dec(raw.get("payment"))
    if kind == "transfer":     # account-to-account move: direction by sign
        kind = "deposit" if payment >= 0 else "withdraw"
    fee = abs(quotation_dec(raw.get("commission")))
    price = quotation_dec(raw.get("price")) if raw.get("price") else None
    return {
        "kind": kind, "traded_at": ts.replace(tzinfo=None),
        "figi": raw.get("figi") or "",
        "instrument_uid": raw.get("instrumentUid") or raw.get("instrumentPositionUid"),
        "qty": qty, "payment": payment, "fee": fee, "price": price,
        "currency": (raw.get("payment") or {}).get("currency", raw.get("currency", "rub")),
        "parent_op_id": raw.get("parentOperationId"),
        "raw": raw,
    }


def sync_operations(session: Session, client: TInvestRest, account: m.Account,
                    date_from: dt.date | None = None,
                    date_to: dt.date | None = None) -> int:
    """Incremental (or backfill) ops pull with cursor + content dedupe."""
    ensure_user(session)
    state = session.get(m.SyncState, account.id) or m.SyncState(account_id=account.id)
    session.add(state)
    start = (date_from or
             (state.last_ops_at.date() - dt.timedelta(days=3) if state.last_ops_at
              else dt.date(2015, 1, 1)))
    end = date_to or dt.date.today()
    cursor = state.ops_cursor if state.last_ops_at else None
    added = 0
    known = {f.figi: f.id for f in session.scalars(sa.select(m.Instrument))}

    win_start = dt.datetime.combine(start, dt.time.min, dt.UTC)
    win_end_limit = dt.datetime.combine(end, dt.time.max, dt.UTC)
    while win_start < win_end_limit:
        win_end = min(win_start + dt.timedelta(days=BACKFILL_WINDOW_DAYS), win_end_limit)
        while True:
            page = client.get_operations_by_cursor(
                account.ext_id, win_start, win_end, cursor=cursor)
            for raw in page.get("items", []):
                norm = _normalize_op(raw, account)
                if norm is None:
                    continue
                figi = norm.pop("figi")
                uid = norm.pop("instrument_uid")
                raw = norm.pop("raw")
                if figi or uid:
                    key = figi or uid
                    if key in known:
                        inst_id = known[key]
                    else:
                        info = {"figi": figi} if figi else {"uid": uid}
                        inst = ensure_instrument(session, client, info)
                        inst_id = inst.id
                        known[figi or uid] = inst_id
                else:
                    inst_id = None
                h = op_dedupe_hash(account.ext_id, figi, norm["kind"],
                                   norm["traded_at"], norm["qty"], norm["payment"],
                                   norm["currency"])
                if session.scalar(sa.select(m.Operation.id)
                                  .where(m.Operation.dedupe_hash == h)):
                    continue
                session.add(m.Operation(
                    account_id=account.id, instrument_id=inst_id,
                    kind=norm["kind"], traded_at=norm["traded_at"], qty=norm["qty"],
                    price=norm["price"], payment=norm["payment"],
                    currency=norm["currency"], commission=norm["fee"],
                    parent_op_id=norm["parent_op_id"], dedupe_hash=h,
                    raw_json=json.dumps(raw, ensure_ascii=False),
                ))
                added += 1
            session.commit()
            cursor = page.get("nextCursor")
            if not page.get("hasNext") or not cursor:
                break
        win_start = win_end
        cursor = None  # cursor is per-window
    state.ops_cursor = None
    state.last_ops_at = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    session.commit()
    return added


# ---------------- snapshot ----------------

def _fx_to_rub(session: Session, currency: str, on_date: dt.date) -> Decimal:
    """RUB per 1 unit of currency; last known rate on/before on_date."""
    cur = (currency or "RUB").upper()
    if cur == "RUB":
        return Decimal(1)
    row = session.scalars(
        sa.select(m.FxRate).where(m.FxRate.currency == cur, m.FxRate.date <= on_date)
        .order_by(sa.desc(m.FxRate.date)).limit(1)).first()
    return row.rate_rub if row else Decimal(1)   # unknown currency: assume RUB-ish

def snapshot_portfolio(session: Session, client: TInvestRest, account: m.Account,
                       on_date: dt.date | None = None) -> bool:
    """Daily snapshot of positions & total; history is ours to keep."""
    on_date = on_date or dt.date.today()
    if session.scalar(sa.select(m.Snapshot.id).where(
            m.Snapshot.account_id == account.id, m.Snapshot.date == on_date)):
        return False
    pf = client.get_portfolio(account.ext_id)
    total = sum((quotation_dec(pf.get(k)) for k in
                 ("totalAmountShares", "totalAmountBonds", "totalAmountEtf",
                  "totalAmountCurrencies", "totalAmountFutures",
                  "totalAmountOptions")), ZERO)
    try:  # DFA/ЦФА accounts are not served by the operations API
        cash_payload = client.get_cash(account.ext_id)
    except Exception:
        log.warning("get_cash failed for account %s; cash=0", account.ext_id)
        cash_payload = {"cash": []}
    cash = sum((_fx_to_rub(session, c.get("currency") or
                           (c.get("money") or {}).get("currency", "rub"), on_date)
                * quotation_dec(c.get("money") or c.get("amount"))
                for c in cash_payload.get("cash", [])), ZERO)
    snap = m.Snapshot(account_id=account.id, date=on_date,
                      total_rub=total + cash, cash_rub=cash, securities_rub=total)
    session.add(snap)
    session.flush()
    for pos in pf.get("positions", []):
        figi = pos.get("figi") or ""
        inst = session.scalar(sa.select(m.Instrument).where(m.Instrument.figi == figi))
        if inst is None:
            inst = ensure_instrument(session, client, {"figi": figi})
        qty = quotation_dec(pos.get("quantity"))
        if qty == 0:
            continue
        market_price = quotation_dec(pos.get("lastPrice") or pos.get("currentPrice")
                                     or pos.get("price"))
        value = market_price * qty
        session.add(m.PositionSnapshot(
            snapshot_id=snap.id, instrument_id=inst.id, qty=qty, price=market_price,
            value_rub=value,
            nkd_rub=quotation_dec(pos.get("accruedInt")),
            unrealized_rub=quotation_dec(pos.get("expectedYield")),
        ))
    state = session.get(m.SyncState, account.id)
    if state:
        state.last_snapshot = on_date
    session.commit()
    return True


# ---------------- catalog: dividends & coupons ----------------

def refresh_instrument_info(session: Session, client: TInvestRest) -> int:
    """Fetch catalog data for instruments that were created minimally from ops,
    plus bonds still missing maturity/nominal (they came from snapshots and
    predate the ISS bond enrichment)."""
    missing_bond_info = sa.and_(
        m.Instrument.kind == "bond",
        sa.not_(sa.exists().where(sa.and_(
            m.BondParams.instrument_id == m.Instrument.id,
            m.BondParams.maturity.is_not(None)))))
    todo = session.scalars(sa.select(m.Instrument).where(
        m.Instrument.figi != "",
        sa.or_(m.Instrument.ticker.is_(None), m.Instrument.kind == "other",
               missing_bond_info))).all()
    done = 0
    for inst in todo:
        try:
            ensure_instrument(session, client, {"figi": inst.figi, "kind": inst.kind})
            done += 1
        except Exception:
            log.warning("catalog info failed for %s", inst.figi)
    session.commit()
    return done


def sync_index_instruments(session: Session, client: TInvestRest,
                           index: str = "IMOEX") -> int:
    """Add catalog entries for index constituents the portfolio does not hold.

    The optimizer plans buys in names the user may not own yet, so it needs
    their lot size / currency / price: without a catalog row they cannot be
    priced at all. Cheap when nothing is missing (no API calls).
    """
    last = session.scalar(sa.select(sa.func.max(m.IndexWeight.date))
                          .where(m.IndexWeight.index_id == index))
    if not last:
        return 0
    tickers = {r.ticker.upper() for r in session.scalars(
        sa.select(m.IndexWeight).where(m.IndexWeight.index_id == index,
                                       m.IndexWeight.date == last))}
    known = {t.upper() for (t,) in session.execute(
        sa.select(m.Instrument.ticker).where(m.Instrument.ticker.is_not(None)))}
    added = 0
    for t in sorted(tickers - known):
        info: dict = {}
        for board in ("TQBR", "TQNE", "TCMA", "SMAL"):
            try:
                info = client.get_catalog("share", {"ticker": t}, class_code=board)
                break
            except Exception:
                continue
        if not info.get("figi"):
            log.warning("index constituent %s not in T-Invest catalog", t)
            continue
        ensure_instrument(session, client, info)
        added += 1
    session.commit()
    return added


def sync_events_calendar(session: Session, client: TInvestRest,
                         horizon_days: int = 400) -> int:
    """Дивидендные реестры акций/БПИФ из T-API (купоны — sync_bond_aci).

    GetDividends отдаёт только подтверждённые реестры (field `dividends`,
    сумма `dividendNet` на акцию, `lastBuyDate` = последний день покупки);
    окна длиннее года API отклоняет — дробим в провайдере."""
    today = dt.date.today()
    added = 0
    from app.service import held_qty_map  # локальный импорт — нет цикла
    held = held_qty_map(session)
    insts = session.scalars(sa.select(m.Instrument).where(
        m.Instrument.kind.in_(("share", "etf")),
        m.Instrument.figi.is_not(None),
        m.Instrument.id.in_(held.keys()))).all()
    for inst in insts:
        try:
            events = client.get_dividends({"figi": inst.figi},
                                          today - dt.timedelta(days=400),
                                          today + dt.timedelta(days=horizon_days))
        except Exception:
            continue  # delisted/no data — non-fatal
        for ev in events:
            rd = ev.get("recordDate") or ev.get("paymentDate")
            if not rd:
                continue
            rec = dt.date.fromisoformat(rd[:10])
            per = quotation_dec(ev.get("dividendNet") or ev.get("dividend"))
            ex = ev.get("lastBuyDate")
            exists = session.scalar(sa.select(m.Dividend.id).where(
                m.Dividend.instrument_id == inst.id,
                m.Dividend.record_date == rec))
            if exists:
                continue
            session.add(m.Dividend(
                instrument_id=inst.id, record_date=rec,
                ex_date=dt.date.fromisoformat(ex[:10]) if ex else None,
                per_share=per, currency=ev.get("currency")
                or (ev.get("dividendNet") or {}).get("currency", "rub"),
            ))
            added += 1
    session.commit()
    return added


def sync_bond_details(session: Session) -> int:
    """Fill maturity/nominal/coupon-frequency for held bonds from MOEX ISS.

    GetInstrumentBy leaves bond_params blank for 'витринные' corporate bonds
    (T-API knows they exist but exposes no bond fields); ISS securities
    description has MATDATE/FACEVALUE/COUPONFREQUENCY for every MOEX issue.
    Only touches bonds still missing those — cheap on re-runs."""
    from app.providers.moex_iss import MoexIss
    incomplete = sa.not_(sa.exists().where(sa.and_(
        m.BondParams.instrument_id == m.Instrument.id,
        m.BondParams.maturity.is_not(None),
        m.BondParams.current_nominal.is_not(None),
        m.BondParams.face_currency.is_not(None))))
    todo = session.scalars(sa.select(m.Instrument).where(
        m.Instrument.kind == "bond", incomplete)).all()
    if not todo:
        return 0
    moex, done = MoexIss(), 0
    # Сначала добираем из синхронизированного bond_catalog (данные уже в БД,
    # надёжнее ISS-обхода), а что не нашли — тянем из ISS по одному.
    for inst in todo:
        cat = session.get(m.BondCatalog, inst.figi)
        if cat is None:
            continue
        bp = session.get(m.BondParams, inst.id)
        if bp is None:
            bp = m.BondParams(instrument_id=inst.id)
            session.add(bp)
        if bp.maturity is None and cat.maturity:
            bp.maturity = cat.maturity
        if bp.current_nominal is None and cat.nominal:
            bp.current_nominal = cat.nominal
        if bp.face_currency is None:
            bp.face_currency = cat.currency or "RUB"
        if bp.coupon_interval_days is None and cat.coupon_per_year:
            bp.coupon_interval_days = round(365 / cat.coupon_per_year)
        if bp.issues_size is None and cat.issue_size:
            bp.issues_size = cat.issue_size
        done += 1
    for inst in todo:
        key = inst.isin or inst.ticker
        if not key:
            continue
        try:
            d = moex.security_details(key)
        except Exception:
            continue
        bp = session.get(m.BondParams, inst.id)
        if bp is None:
            bp = m.BondParams(instrument_id=inst.id)
            session.add(bp)
        if d.get("mat_date") and bp.maturity is None:
            bp.maturity = d["mat_date"]
        unit = (d.get("face_unit") or "SUR").upper()
        ccy = {"SUR": "RUB", "RUB": "RUB"}.get(unit, unit)
        if d.get("face_value"):
            if bp.current_nominal is None:
                bp.current_nominal = Decimal(str(d["face_value"]))
            if bp.face_currency is None:
                bp.face_currency = ccy
        if d.get("coupon_freq") and bp.coupon_interval_days is None:
            bp.coupon_interval_days = round(365 / d["coupon_freq"])
        if d.get("issue_size") and bp.issues_size is None:
            bp.issues_size = int(d["issue_size"])
        done += 1
    moex.close()
    session.commit()
    return done


def sync_bond_aci(session: Session, client: TInvestRest,
                  horizon_days: int = 400) -> int:
    """НКД и купонный календарь из GetAccruedInterests для держимых облигаций.

    У «витринных» корпоративных бумаг T-API не отдаёт ни GetBondBy, ни
    GetBondCoupons, но история НКД есть всегда: сброс НКД — дата купона,
    значение перед сбросом — его размер. Будущие купоны достраиваются равным
    шагом (прогноз) на горизонте horizon_days. Возвращает число бумаг."""
    held = dict(session.execute(
        sa.select(m.Operation.instrument_id,
                  sa.func.sum(sa.case((m.Operation.kind == "buy", m.Operation.qty),
                                      (m.Operation.kind == "sell", -m.Operation.qty))))
        .where(m.Operation.instrument_id.is_not(None))
        .group_by(m.Operation.instrument_id)).all())
    today = dt.date.today()
    until = today + dt.timedelta(days=horizon_days)

    def upsert_coupon(iid: int, day: dt.date, amount: Decimal) -> None:
        if not session.scalar(sa.select(m.BondCoupon.id).where(
                m.BondCoupon.instrument_id == iid, m.BondCoupon.pay_date == day)):
            session.add(m.BondCoupon(instrument_id=iid, pay_date=day, amount=amount))

    done = 0
    for inst in session.scalars(sa.select(m.Instrument).where(
            m.Instrument.kind == "bond", m.Instrument.figi != "")):
        if held.get(inst.id, ZERO) <= 0:
            continue
        try:
            rows = client.get_accrued_interests(inst.figi)
        except Exception:
            log.debug("accrued interests unavailable for %s", inst.figi)
            continue
        if not rows:
            continue
        bp = session.get(m.BondParams, inst.id)
        if bp is None:
            bp = m.BondParams(instrument_id=inst.id)
            session.add(bp)
        upto = [r for r in rows if r["date"] <= today]
        if upto:
            bp.aci_date, bp.aci_value = upto[-1]["date"], upto[-1]["value"]
            if upto[-1]["nominal"] and not bp.current_nominal:
                bp.current_nominal = upto[-1]["nominal"]

        pays: list[tuple[dt.date, Decimal]] = []
        prev = None
        for r in rows:            # НКД обнуляется в дату выплаты купона
            if prev and prev["value"] > 0 and r["value"] * 2 <= prev["value"]:
                pays.append((r["date"], prev["value"]))
            prev = r
        for day, amount in pays:
            upsert_coupon(inst.id, day, amount.quantize(Decimal("0.0001")))

        if bp.coupon_interval_days is None and len(pays) > 1:
            gaps = sorted((b[0] - a[0]).days for a, b in itertools.pairwise(pays))
            bp.coupon_interval_days = gaps[len(gaps) // 2]

        last = max(pays, default=None)
        step = bp.coupon_interval_days or 0
        if last and 7 <= step <= 400:
            end = min(bp.maturity or until, until)
            day = last[0] + dt.timedelta(days=step)
            while day <= end:
                upsert_coupon(inst.id, day, last[1].quantize(Decimal("0.0001")))
                day += dt.timedelta(days=step)
        done += 1
    session.commit()
    return done


# ---------------- index weights ----------------

def sync_index_weights(session: Session, from_date: dt.date,
                       to_date: dt.date | None = None,
                       index: str = "IMOEX") -> int:
    from app.providers.moex_iss import MoexIss
    moex = MoexIss()
    try:
        rows = moex.index_weights(index, from_date, to_date or dt.date.today())
    finally:
        moex.close()
    added = 0
    for r in rows:
        d, ticker, weight = r.get("tradedate") or r.get("date"), r.get("ticker"), r.get("weight")
        if not d or not ticker or weight is None:
            continue
        exists = session.scalar(sa.select(m.IndexWeight).where(
            m.IndexWeight.index_id == index,
            m.IndexWeight.date == dt.date.fromisoformat(d),
            m.IndexWeight.ticker == ticker))
        if exists:
            exists.weight = float(weight)
            continue
        session.add(m.IndexWeight(index_id=index,
                                  date=dt.date.fromisoformat(d),
                                  ticker=ticker, weight=float(weight)))
        added += 1
    session.commit()
    return added


def sync_fx(session: Session, on_date: dt.date | None = None) -> dict:
    from app.providers import cbr
    on_date = on_date or dt.date.today()
    try:
        rates = cbr.get_rates(on_date)
    except Exception:
        return {}
    for cur, rate in rates.items():
        row = session.get(m.FxRate, (on_date, cur))
        if row is None:
            session.add(m.FxRate(date=on_date, currency=cur, rate_rub=rate))
    session.commit()
    return rates


def sync_benchmark(session: Session, date_from: dt.date,
                   date_to: dt.date | None = None) -> int:
    """Benchmark history (IMOEX price index as a stand-in for MCFTR: free ISS
    history does not serve total-return indices). Stored in prices_daily under
    a synthetic instrument BENCH so charts can index it to the portfolio."""
    from app.providers.moex_iss import MoexIss
    date_to = date_to or dt.date.today()
    moex = MoexIss()
    try:
        rows = moex.index_history("IMOEX", date_from, date_to)
    finally:
        moex.close()
    inst = session.scalar(sa.select(m.Instrument).where(m.Instrument.ticker == "BENCH"))
    if inst is None:
        inst = m.Instrument(figi="BENCH-IMOEX", ticker="BENCH", kind="other",
                            currency="RUB", lot=1,
                            name="IMOEX (цена; замена MCFTR)")
        session.add(inst)
        session.flush()
    added = 0
    for r in rows:
        d, close = r.get("TRADEDATE"), r.get("CLOSE")
        if not d or close is None:
            continue
        key = (inst.id, dt.date.fromisoformat(d))
        if session.get(m.PriceDaily, key) is None:
            session.add(m.PriceDaily(instrument_id=inst.id, date=key[1],
                                     close=Decimal(str(close))))
            added += 1
    session.commit()
    return added


def sync_prices(session: Session, client: TInvestRest,
                backfill_days: int | None = None) -> int:
    """Refresh prices_daily for all held instruments.

    Without backfill_days: one batch of GetLastPrices (today's close).
    With backfill_days: daily candles per instrument for the last N days
    (first run / restoring chart history).
    """
    from app.core.fifo import positions_from_ops  # noqa: F401 (conceptual dep)
    figis = {f.figi: f.id for f in session.scalars(sa.select(m.Instrument))}
    held = {i for (a, i) in _held_pairs(session)}
    # index constituents too: the optimizer needs prices of names not held yet
    last_w = session.scalar(sa.select(sa.func.max(m.IndexWeight.date))
                            .where(m.IndexWeight.index_id == "IMOEX"))
    idx_ids: set[int] = set()
    if last_w:
        idx_ids = set(session.scalars(
            sa.select(m.Instrument.id).where(sa.func.upper(m.Instrument.ticker).in_(
                sa.select(m.IndexWeight.ticker).where(
                    m.IndexWeight.index_id == "IMOEX",
                    m.IndexWeight.date == last_w)))))
    targets = [(figi, iid) for figi, iid in figis.items()
               if iid in held or iid in idx_ids]
    if not targets:
        return 0
    added = 0
    today = dt.date.today()
    if backfill_days:
        start = dt.datetime.combine(today - dt.timedelta(days=backfill_days),
                                    dt.time.min, dt.UTC)
        end = dt.datetime.combine(today, dt.time.min, dt.UTC)
        for figi, iid in targets:
            try:
                candles = client.get_candles(figi, "1d", start, end)
            except Exception:
                log.warning("candles failed for %s", figi)
                continue
            for c in candles:
                d = dt.date.fromisoformat(c["time"][:10])
                key = (iid, d)
                if session.get(m.PriceDaily, key) is None:
                    session.add(m.PriceDaily(instrument_id=iid, date=d,
                                             close=quotation_dec(c.get("close"))))
                    added += 1
            session.commit()
        return added
    for i in range(0, len(targets), 500):  # GetLastPrices batch limit
        chunk = targets[i:i + 500]
        resp = client.get_last_prices([f for f, _ in chunk])
        id_by_figi = dict(chunk)
        for p in resp:
            iid = id_by_figi.get(p.get("figi", ""))
            if iid is None:
                continue
            price = quotation_dec(p.get("price"))
            if price <= 0:
                continue
            row = session.get(m.PriceDaily, (iid, today))
            if row is None:
                session.add(m.PriceDaily(instrument_id=iid, date=today, close=price))
                added += 1
            else:
                row.close = price
    session.commit()
    return added


def _held_pairs(session: Session) -> set[tuple[int, int]]:
    """(account_id, instrument_id) with open positions."""
    out: set[tuple[int, int]] = set()
    for lot in session.scalars(sa.select(m.TaxLot).where(m.TaxLot.qty_left > 0)):
        out.add((lot.account_id, lot.instrument_id))
    return out


# ---------------- recalc (derived state) ----------------

def sync_universe(session: Session, client: TInvestRest,
                  wanted: list[tuple[str, str]],
                  backfill_days: int | None = None) -> dict:
    """Гарантировать инструмент и цены для конкретных тикеров ((ticker,
    class_code) — пресеты «All Weather», стресс-вселенная). Инструменты
    создаёт, цены дописывает в prices_daily; свежие (≤7 дней) не трогает."""
    resolved: dict[str, int] = {}
    failed: list[str] = []
    for ticker, cc in wanted:
        inst = session.scalar(sa.select(m.Instrument).where(
            sa.func.upper(m.Instrument.ticker) == ticker.upper()))
        if inst is None:
            try:
                info = client.get_catalog("share", {"ticker": ticker},
                                          class_code=cc)
                inst = ensure_instrument(session, client, info)
            except Exception:
                log.warning("universe: %s не найден в каталоге брокера", ticker)
                failed.append(ticker)
                continue
        resolved[ticker] = inst.id
    session.commit()
    # «Витринные» ОФЗ: GetInstrumentBy не отдаёт номинал/сроки — добираем из
    # синхронизированного каталога облигаций, иначе цена лота считается нулевой.
    for iid in sorted(set(resolved.values())):
        inst = session.get(m.Instrument, iid)
        if inst.kind != "bond":
            continue
        cat = session.get(m.BondCatalog, inst.figi)
        if cat is None:
            continue
        bp = inst.bond_params
        if bp is None:
            bp = m.BondParams(instrument_id=inst.id)
            session.add(bp)
        if bp.maturity is None and cat.maturity:
            bp.maturity = cat.maturity
        if (inst.nominal is None or not inst.nominal) and cat.nominal:
            inst.nominal = cat.nominal
            bp.current_nominal = cat.nominal
        if not bp.face_currency and cat.currency and cat.currency != "RUB":
            bp.face_currency = cat.currency
        if not inst.name and cat.name:
            inst.name = cat.name
    session.commit()
    pairs = [(session.get(m.Instrument, iid).figi, iid)
             for iid in sorted(set(resolved.values()))]
    today = dt.date.today()
    added = 0
    stale = [(f, i) for f, i in pairs
             if session.scalar(
                 sa.select(sa.func.max(m.PriceDaily.date)).where(
                     m.PriceDaily.instrument_id == i,
                     m.PriceDaily.date >= today - dt.timedelta(days=7))) is None]
    if not stale:
        return {"resolved": resolved, "failed": failed, "prices_added": 0}
    if backfill_days:
        start = dt.datetime.combine(today - dt.timedelta(days=backfill_days),
                                    dt.time.min, dt.UTC)
        end = dt.datetime.combine(today, dt.time.min, dt.UTC)
        for figi, iid in stale:
            try:
                candles = client.get_candles(figi, "1d", start, end)
            except Exception:
                log.warning("universe: свечи %s не отдались", figi)
                continue
            for c in candles:
                d = dt.date.fromisoformat(c["time"][:10])
                if session.get(m.PriceDaily, (iid, d)) is None:
                    session.add(m.PriceDaily(instrument_id=iid, date=d,
                                             close=quotation_dec(c.get("close"))))
                    added += 1
    else:
        for i in range(0, len(stale), 500):
            resp = client.get_last_prices([f for f, _ in stale[i:i + 500]])
            id_by_figi = dict(stale)
            for p in resp:
                iid = id_by_figi.get(p.get("figi", ""))
                price = quotation_dec(p.get("price"))
                if iid is None or price <= 0:
                    continue
                if session.get(m.PriceDaily, (iid, today)) is None:
                    session.add(m.PriceDaily(instrument_id=iid, date=today,
                                             close=price))
                    added += 1
    session.commit()
    return {"resolved": resolved, "failed": failed, "prices_added": added}


def sync_bond_catalog(session: Session, client: TInvestRest) -> dict:
    """Весь каталог облигаций брокера → bond_catalog: поиск и фильтры рынка
    (рейтинги АКРА/Эксперт РА, замещающие, субординированные, плавающий купон).
    Перезаписывает справочник целиком, делisting-нутые выпуски удаляет."""
    raw = client.get_bonds_catalog()
    if not raw:
        return {"total": 0, "added": 0, "updated": 0, "removed": 0}
    seen: set[str] = set()
    added = updated = 0
    for x in raw:
        figi = x.get("figi")
        if not figi:
            continue
        seen.add(figi)
        level, agency, rdate = B.best_rating(x.get("ratings") or [])
        maturity = None
        if x.get("maturityDate"):
            try:
                maturity = dt.date.fromisoformat(str(x["maturityDate"])[:10])
            except ValueError:
                pass
        issue = str(x.get("issueSize") or "")
        fields = {
            "isin": x.get("isin"), "ticker": x.get("ticker"),
            "name": x.get("name") or "", "class_code": x.get("classCode"),
            "currency": (x.get("currency") or "rub").upper(),
            "lot": int(x.get("lot") or 1),
            "nominal": quotation_dec(x.get("nominal")),
            "maturity": maturity,
            "coupon_per_year": x.get("couponQuantityPerYear"),
            "floating": bool(x.get("floatingCouponFlag")),
            "perpetual": bool(x.get("perpetualFlag")),
            "subordinated": bool(x.get("subordinatedFlag")),
            "replaced": x.get("bondType") == "BOND_TYPE_REPLACED",
            "qual_only": bool(x.get("forQualInvestorFlag")),
            "liquidity": bool(x.get("liquidityFlag")),
            "tradable": bool(x.get("apiTradeAvailableFlag", True)),
            "rating_level": level, "rating_rank": B.rating_rank(level),
            "rating_agency": agency, "rating_date": rdate,
            "issue_size": int(issue) if issue.isdigit() else None,
            "country_risk": x.get("countryOfRiskName"), "sector": x.get("sector"),
        }
        row = session.get(m.BondCatalog, figi)
        if row is None:
            session.add(m.BondCatalog(figi=figi, **fields))
            added += 1
        else:
            for k, v in fields.items():
                setattr(row, k, v)
            updated += 1
    removed = 0
    for row in session.scalars(sa.select(m.BondCatalog)):
        if row.figi not in seen:
            session.delete(row)
            removed += 1
    session.commit()
    out = {"total": len(seen), "added": added, "updated": updated, "removed": removed}
    log.info("bond catalog: %s", out)
    return out


def recalc(session: Session, year: int | None = None) -> dict:
    """Rebuild tax_lots & fifo_matches & events from operations. Idempotent."""
    user = ensure_user(session)
    ops = session.scalars(sa.select(m.Operation)).all()
    acc_ext = {a.id: a.ext_id for a in session.scalars(sa.select(m.Account))}
    core_ops = [
        Op(id=o.id, account_id=o.account_id, instrument_id=o.instrument_id or 0,
           kind=o.kind, traded_at=o.traded_at, qty=o.qty, payment=o.payment,
           commission=o.commission, base_kind="market")
        for o in ops if o.instrument_id
    ]
    result = build_fifo(core_ops, get_settings().ldv_years)

    session.execute(sa.delete(m.FifoMatch))
    session.execute(sa.delete(m.TaxLot))
    lot_db_ids: list[int] = []
    for lot in result.lots:
        row = m.TaxLot(
            account_id=lot.account_id, instrument_id=lot.instrument_id,
            buy_op_id=lot.buy_op_id, opened_at=lot.opened_at,
            qty_open=lot.qty_open, qty_left=lot.qty_left,
            unit_cost=lot.unit_cost, ldv_date=lot.ldv_date,
        )
        session.add(row)
        session.flush()
        lot_db_ids.append(row.id)
    for match in result.matches:
        session.add(m.FifoMatch(
            account_id=match.account_id,
            sell_op_id=match.sell_op_id,
            lot_id=lot_db_ids[match.lot_id - 1] if match.lot_id else None,
            qty=match.qty, proceeds=match.proceeds, cost=match.cost,
            pnl=match.pnl,
            held_days=match.held_days, year=match.year, base_kind=match.base_kind,
        ))

    # events: ЛДВ window + december checklist + offers/coupons due
    session.execute(sa.delete(m.Event).where(m.Event.kind.in_(
        ("ldv", "december", "coupon", "offer", "rebalance"))))
    today = dt.date.today()
    for lot in result.lots:
        if lot.qty_left > 0 and 0 <= (lot.ldv_date - today).days <= 180:
            session.add(m.Event(user_id=user.id, kind="ldv", due_at=lot.ldv_date,
                                payload_json=json.dumps(
                                    {"lot_id": lot_db_ids[result.lots.index(lot)],
                                     "account": acc_ext.get(lot.account_id, "")})))
    for bp in session.scalars(sa.select(m.BondParams).where(
            m.BondParams.offer_date.is_not(None))):
        if bp.offer_date > today:
            session.add(m.Event(user_id=user.id, kind="offer", due_at=bp.offer_date,
                                payload_json=json.dumps({"instrument_id": bp.instrument_id})))
    for bc in session.scalars(sa.select(m.BondCoupon).where(
            m.BondCoupon.pay_date >= today)):
        session.add(m.Event(user_id=user.id, kind="coupon", due_at=bc.pay_date,
                            payload_json=json.dumps({"instrument_id": bc.instrument_id,
                                                     "amount": str(bc.amount)})))
    dec = dt.date(today.year, 12, 15)
    if today <= dec:
        session.add(m.Event(user_id=user.id, kind="december", due_at=dec,
                            payload_json="{}"))
    session.commit()
    return {"lots": len(result.lots), "matches": len(result.matches)}
