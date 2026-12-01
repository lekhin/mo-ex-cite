"""SQLAlchemy models — full schema from the spec.

Conventions:
* money: Money type (INTEGER nano in DB / Decimal in code);
* quantities: Qty type (INTEGER x10^6);
* timestamps: naive UTC datetimes in DB, MSK for display only;
* everything derived (tax_lots, fifo_matches, position_snapshots) is
  recomputed from `operations` — the single source of truth.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.money import Money, Qty
from app.db import Base

# ---- enums as plain string constants (SQLite friendly) ----

OP_KINDS = ("buy", "sell", "dividend", "coupon", "amortization", "fee", "tax",
            "deposit", "withdraw", "etf_commission", "payment")
INSTRUMENT_KINDS = ("share", "bond", "etf", "currency", "other")
TAX_BASES = ("market", "non_market", "derivatives", "dividends", "other")
# 'market' = обращающиеся на ОРЦБ ЦБ и ПФИ; 'dividends' — отдельная база,
# убытками по бумагам не уменьшается.


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[dt.datetime] = mapped_column(default=lambda: dt.datetime.now(dt.UTC))
    settings_json: Mapped[str] = mapped_column(default="{}")


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id"), index=True)
    ext_id: Mapped[str] = mapped_column(sa.String(64))          # account_id from API
    kind: Mapped[str] = mapped_column(sa.String(16), default="broker")  # broker|iis
    name: Mapped[str] = mapped_column(sa.String(128), default="")
    status: Mapped[str] = mapped_column(sa.String(16), default="opened")


class Token(Base):
    __tablename__ = "tokens"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id"), index=True)
    provider: Mapped[str] = mapped_column(sa.String(32), default="tinvest")
    token_encrypted: Mapped[str] = mapped_column(sa.Text)
    scope: Mapped[str] = mapped_column(sa.String(16), default="read_only")


class Portfolio(Base):
    """Real or virtual (what-if) portfolio frame."""
    __tablename__ = "portfolios"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(sa.String(128))
    kind: Mapped[str] = mapped_column(sa.String(16), default="real")  # real|virtual
    account_id: Mapped[int | None] = mapped_column(sa.ForeignKey("accounts.id"))


class Instrument(Base):
    __tablename__ = "instruments"
    id: Mapped[int] = mapped_column(primary_key=True)
    figi: Mapped[str] = mapped_column(sa.String(32), unique=True)
    uid: Mapped[str | None] = mapped_column(sa.String(64))
    isin: Mapped[str | None] = mapped_column(sa.String(16), index=True)
    ticker: Mapped[str | None] = mapped_column(sa.String(32), index=True)
    class_code: Mapped[str | None] = mapped_column(sa.String(32))
    kind: Mapped[str] = mapped_column(sa.String(16))            # INSTRUMENT_KINDS
    currency: Mapped[str] = mapped_column(sa.String(8), default="RUB")
    lot: Mapped[int] = mapped_column(sa.Integer, default=1)
    nominal: Mapped[Decimal | None] = mapped_column(Money)
    sector: Mapped[str | None] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.String(256), default="")
    updated_at: Mapped[dt.datetime] = mapped_column(
        default=lambda: dt.datetime.now(dt.UTC),
        onupdate=lambda: dt.datetime.now(dt.UTC),
    )

    bond_params: Mapped[BondParams | None] = relationship(back_populates="instrument")


class BondParams(Base):
    __tablename__ = "bond_params"
    instrument_id: Mapped[int] = mapped_column(
        sa.ForeignKey("instruments.id"), primary_key=True)
    maturity: Mapped[dt.date | None] = mapped_column(sa.Date)
    offer_date: Mapped[dt.date | None] = mapped_column(sa.Date)
    coupon_kind: Mapped[str | None] = mapped_column(sa.String(16))
    coupon_interval_days: Mapped[int | None] = mapped_column(sa.Integer)
    current_nominal: Mapped[Decimal | None] = mapped_column(Money)  # amortization-aware
    issues_size: Mapped[int | None] = mapped_column(sa.BigInteger)
    # НКД по данным брокера (GetAccruedInterests): точное значение на aci_date;
    # надёжнее расписания купонов, которого у «витринных» бумаг в API нет
    aci_value: Mapped[Decimal | None] = mapped_column(Money)
    aci_date: Mapped[dt.date | None] = mapped_column(sa.Date)
    # валюта номинала: у «валютных» выпусков (FACEUNIT=USD) номинал и купоны
    # номинированы в валюте, расчёты на бирже — в рублях по курсу
    face_currency: Mapped[str | None] = mapped_column(sa.String(8))

    instrument: Mapped[Instrument] = relationship(back_populates="bond_params")


class BondCoupon(Base):
    __tablename__ = "bond_coupons"
    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(sa.ForeignKey("instruments.id"), index=True)
    pay_date: Mapped[dt.date] = mapped_column(sa.Date)
    record_date: Mapped[dt.date | None] = mapped_column(sa.Date)
    amount: Mapped[Decimal] = mapped_column(Money)              # per bond, in currency


class Dividend(Base):
    __tablename__ = "dividends"
    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(sa.ForeignKey("instruments.id"), index=True)
    record_date: Mapped[dt.date | None] = mapped_column(sa.Date)
    ex_date: Mapped[dt.date | None] = mapped_column(sa.Date)
    per_share: Mapped[Decimal] = mapped_column(Money)
    currency: Mapped[str] = mapped_column(sa.String(8), default="RUB")


class FxRate(Base):
    __tablename__ = "fx_rates"
    date: Mapped[dt.date] = mapped_column(sa.Date, primary_key=True)
    currency: Mapped[str] = mapped_column(sa.String(8), primary_key=True)
    rate_rub: Mapped[Decimal] = mapped_column(Money)


class PriceDaily(Base):
    __tablename__ = "prices_daily"
    instrument_id: Mapped[int] = mapped_column(
        sa.ForeignKey("instruments.id"), primary_key=True)
    date: Mapped[dt.date] = mapped_column(sa.Date, primary_key=True)
    close: Mapped[Decimal] = mapped_column(Money)               # price-currency units
    volume: Mapped[int | None] = mapped_column(sa.BigInteger)


class Operation(Base):
    """Single source of truth. Deduplicated by content hash, not API id."""
    __tablename__ = "operations"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    instrument_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("instruments.id"), index=True)
    kind: Mapped[str] = mapped_column(sa.String(24), index=True)  # OP_KINDS
    traded_at: Mapped[dt.datetime] = mapped_column(sa.DateTime, index=True)
    qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal(0))
    price: Mapped[Decimal | None] = mapped_column(Money)
    payment: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))  # signed, RUB
    currency: Mapped[str] = mapped_column(sa.String(8), default="RUB")
    commission: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    parent_op_id: Mapped[str | None] = mapped_column(sa.String(64), index=True)
    dedupe_hash: Mapped[str] = mapped_column(sa.String(64), unique=True)
    raw_json: Mapped[str] = mapped_column(sa.Text, default="")


class TaxLot(Base):
    __tablename__ = "tax_lots"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    instrument_id: Mapped[int] = mapped_column(sa.ForeignKey("instruments.id"), index=True)
    buy_op_id: Mapped[int] = mapped_column(sa.ForeignKey("operations.id"))
    opened_at: Mapped[dt.datetime] = mapped_column(sa.DateTime)
    qty_open: Mapped[Decimal] = mapped_column(Qty)
    qty_left: Mapped[Decimal] = mapped_column(Qty)
    unit_cost: Mapped[Decimal] = mapped_column(Money)           # RUB, fee-allocated
    ldv_date: Mapped[dt.date | None] = mapped_column(sa.Date)   # long-term ownership date


class FifoMatch(Base):
    __tablename__ = "fifo_matches"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(sa.Integer, index=True, default=1)
    sell_op_id: Mapped[int] = mapped_column(sa.ForeignKey("operations.id"), index=True)
    lot_id: Mapped[int | None] = mapped_column(sa.ForeignKey("tax_lots.id"), nullable=True)
    qty: Mapped[Decimal] = mapped_column(Qty)
    proceeds: Mapped[Decimal] = mapped_column(Money)
    cost: Mapped[Decimal] = mapped_column(Money)
    pnl: Mapped[Decimal] = mapped_column(Money)
    held_days: Mapped[int] = mapped_column(sa.Integer)
    year: Mapped[int] = mapped_column(sa.Integer, index=True)
    base_kind: Mapped[str] = mapped_column(sa.String(16), default="market")


class LossCarryforward(Base):
    __tablename__ = "loss_carryforward"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id"), index=True)
    year: Mapped[int] = mapped_column(sa.Integer)
    base_kind: Mapped[str] = mapped_column(sa.String(16))
    amount_left: Mapped[Decimal] = mapped_column(Money)         # positive = loss to use
    expires_year: Mapped[int] = mapped_column(sa.Integer)


class Snapshot(Base):
    __tablename__ = "snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    date: Mapped[dt.date] = mapped_column(sa.Date, index=True)
    total_rub: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    cash_rub: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    securities_rub: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))

    positions: Mapped[list[PositionSnapshot]] = relationship(
        back_populates="snapshot", cascade="all, delete-orphan")


class PositionSnapshot(Base):
    __tablename__ = "position_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(sa.ForeignKey("snapshots.id"), index=True)
    instrument_id: Mapped[int] = mapped_column(sa.ForeignKey("instruments.id"))
    qty: Mapped[Decimal] = mapped_column(Qty)
    price: Mapped[Decimal] = mapped_column(Money)
    value_rub: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    nkd_rub: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    unrealized_rub: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))

    snapshot: Mapped[Snapshot] = relationship(back_populates="positions")


class IndexWeight(Base):
    __tablename__ = "index_weights"
    index_id: Mapped[str] = mapped_column(sa.String(16), primary_key=True)  # IMOEX/MCFTR
    date: Mapped[dt.date] = mapped_column(sa.Date, primary_key=True)
    ticker: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    weight: Mapped[float] = mapped_column(sa.Float)  # percent of index, REAL is fine


class IndexExclusion(Base):
    """Тикер, который владелец не хочет покупать: оптимизатор исключает его из
    докупок, вес перераспределяется на остальные бумаги индекса."""
    __tablename__ = "index_exclusions"
    ticker: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    note: Mapped[str | None] = mapped_column(sa.String(128))
    created_at: Mapped[dt.datetime] = mapped_column(default=lambda: dt.datetime.now(dt.UTC))


class Strategy(Base):
    __tablename__ = "strategies"
    id: Mapped[int] = mapped_column(primary_key=True)
    portfolio_id: Mapped[int | None] = mapped_column(sa.ForeignKey("portfolios.id"))
    kind: Mapped[str] = mapped_column(sa.String(32), default="index_track")
    params_json: Mapped[str] = mapped_column(default="{}")


class TargetWeight(Base):
    __tablename__ = "target_weights"
    id: Mapped[int] = mapped_column(primary_key=True)
    strategy_id: Mapped[int] = mapped_column(sa.ForeignKey("strategies.id"), index=True)
    date: Mapped[dt.date] = mapped_column(sa.Date)
    instrument_id: Mapped[int] = mapped_column(sa.ForeignKey("instruments.id"))
    weight: Mapped[float] = mapped_column(sa.Float)  # renormalized, 0..1


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(sa.ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(sa.String(24), index=True)
    # drift | ldv | coupon | offer | dividend | december | rebalance
    due_at: Mapped[dt.date | None] = mapped_column(sa.Date, index=True)
    payload_json: Mapped[str] = mapped_column(default="{}")
    status: Mapped[str] = mapped_column(sa.String(16), default="open")  # open|done|acked


class SyncState(Base):
    __tablename__ = "sync_state"
    account_id: Mapped[int] = mapped_column(sa.ForeignKey("accounts.id"), primary_key=True)
    ops_cursor: Mapped[str | None] = mapped_column(sa.Text)
    last_ops_at: Mapped[dt.datetime | None] = mapped_column(sa.DateTime)
    last_snapshot: Mapped[dt.date | None] = mapped_column(sa.Date)
    last_catalog_sync: Mapped[dt.datetime | None] = mapped_column(sa.DateTime)


class BondCatalog(Base):
    """Справочник ВСЕХ облигаций брокерского каталога (InstrumentsService/
    Bonds): поиск и фильтры рынка («простые ААА», «замещающие», …).
    Отдельно от instruments — там только бумаги, с которыми что-то было."""
    __tablename__ = "bond_catalog"
    figi: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    isin: Mapped[str | None] = mapped_column(sa.String(16), index=True)
    ticker: Mapped[str | None] = mapped_column(sa.String(32), index=True)
    name: Mapped[str] = mapped_column(sa.String(256), default="")
    class_code: Mapped[str | None] = mapped_column(sa.String(32), index=True)
    currency: Mapped[str] = mapped_column(sa.String(8), default="RUB")
    lot: Mapped[int] = mapped_column(sa.Integer, default=1)
    nominal: Mapped[Decimal | None] = mapped_column(Money)
    maturity: Mapped[dt.date | None] = mapped_column(sa.Date, index=True)
    coupon_per_year: Mapped[int | None] = mapped_column(sa.Integer)
    floating: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    perpetual: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    subordinated: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    replaced: Mapped[bool] = mapped_column(sa.Boolean, default=False)  # замещающая
    qual_only: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    liquidity: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    tradable: Mapped[bool] = mapped_column(sa.Boolean, default=True)
    # Лучший действующий рейтинг (АКРА/Эксперт РА): наивысший из самых
    # свежих на каждый агент. None — рейтинг не назначен/не передан.
    rating_level: Mapped[str | None] = mapped_column(sa.String(8), index=True)
    rating_rank: Mapped[int | None] = mapped_column(sa.Integer, index=True)
    rating_agency: Mapped[str | None] = mapped_column(sa.String(32))
    rating_date: Mapped[dt.date | None] = mapped_column(sa.Date)
    issue_size: Mapped[int | None] = mapped_column(sa.BigInteger)
    country_risk: Mapped[str | None] = mapped_column(sa.String(64))
    sector: Mapped[str | None] = mapped_column(sa.String(64))
    updated_at: Mapped[dt.datetime] = mapped_column(
        default=lambda: dt.datetime.now(dt.UTC),
        onupdate=lambda: dt.datetime.now(dt.UTC),
    )
