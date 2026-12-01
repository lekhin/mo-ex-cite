"""Пресеты стратегий для плана докупок — «подстроить портфель под …».

Пресет = целевые веса по КЛАССАМ активов. Каждый класс:
  * `weight` — целевая доля портфеля;
  * `match`  — как распознать уже держимые бумаги этого класса (kind/ticker/
               подстрока названия), чтобы существующие позиции зачитывались
               в класс, а не считались «нулевыми»;
  * `buy`    — чем докупать класс: фиксированные тикеры с запасными (`tickers`)
               или динамический подбор ОФЗ из bond_catalog по горизонту (`ofz`).

Так «Всепогодный» корректно работает поверх живого портфеля: держимые акции
идут в класс «Акции» (перекуплен → не докупаем), недостающие ОФЗ/золото —
докупаются. Бумага относится ровно в один класс (первый совпавший сверху вниз).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core import models as m


@dataclass(frozen=True)
class Match:
    """Критерии отнесения позиции к классу (по ticker/name/kind).

    `bounds=(from,to)` — если задан, в класс берутся только бумаги kind=bond с
    погашением внутри окна: так держимые ОФЗ раскладываются по длинным/средним."""
    kinds: tuple[str, ...] = ()
    tickers: tuple[str, ...] = ()
    name_has: tuple[str, ...] = ()      # подстрока названия (нижний регистр)

    def hit(self, ticker: str | None, name: str | None, kind: str | None,
            bounds: tuple[dt.date, dt.date] | None = None,
            maturity: dt.date | None = None) -> bool:
        t = (ticker or "").upper()
        n = (name or "").lower()
        k = (kind or "").lower()
        if bounds is not None:
            return (k == "bond" and maturity is not None
                    and bounds[0] <= maturity <= bounds[1])
        if t and t in self.tickers:
            return True
        if any(s in n for s in self.name_has):
            return True
        return bool(k) and k in self.kinds


@dataclass(frozen=True)
class PresetClass:
    label: str
    weight: float                      # целевая доля класса 0..1
    match: Match                       # зачёт уже держимого
    tickers: tuple[tuple[str, str], ...] = ()   # (ticker, class_code) для докупки
    ofz: dict | None = None            # критерии подбора ОФЗ из каталога
    take: int = 1                      # на сколько ОФЗ делить докупку
    note: str = ""
    bt_proxy: tuple[str, str] | None = None   # (ticker, cc) для бэктеста на истории


@dataclass(frozen=True)
class Preset:
    key: str
    title: str
    note: str
    classes: tuple[PresetClass, ...]


_SHARE = Match(kinds=("share",))


PRESETS: dict[str, Preset] = {
    "all_weather": Preset(
        key="all_weather",
        title="Всепогодный портфель (Рэй Далио)",
        note="Классика All Weather: акции 30%, длинные облигации 40%, средние "
             "облигации 15%, золото 7,5%, сырьё 7,5%. Идея — переживать любую "
             "фазу экономики: рецессия/дефляция (длинные ОФЗ), рост (акции), "
             "инфляция (золото и сырьё). Держимые акции/облигации зачитываются "
             "в свои классы — докупаются только недостающие.",
        classes=(
            PresetClass("Золото", 0.075,
                        match=Match(tickers=("GLDRUB_TOM", "GLDRUB", "CNYGLD",
                                             "TGLD", "GOLD", "ZOLGA", "ZOLG"),
                                    name_has=("золот", "gold")),
                        tickers=(("GLDRUB_TOM", "CETS"), ("TGLD", "TQBR")),
                        note="физическое золото на MOEX либо фонд на золото",
                        bt_proxy=("GOLD", "TQBR")),
            PresetClass("Сырьё", 0.075,
                        match=Match(tickers=("GMKN", "NLMK", "PLZL", "MTLR",
                                             "ALRS", "RUAL", "TRMK", "MAGN")),
                        tickers=(("GMKN", "TQBR"), ("NLMK", "TQBR")),
                        note="товарная часть через горно-металлургию — ближайший "
                             "доступный аналог сырьевой корзины",
                        bt_proxy=("GMKN", "TQBR")),
            PresetClass("Длинные ОФЗ", 0.40,
                        match=Match(kinds=("bond",)),
                        ofz={"min_years": 12}, take=2,
                        note="защитная часть; длиннее — сильнее растёт в кризис",
                        bt_proxy=("OBLG", "TQBR")),
            PresetClass("Средние ОФЗ", 0.15,
                        match=Match(kinds=("bond",)),
                        ofz={"min_years": 5, "max_years": 12}, take=2,
                        bt_proxy=("OBLG", "TQBR")),
            PresetClass("Акции", 0.30,
                        match=_SHARE,
                        tickers=(("EQMX", "TQBR"), ("SBMX", "TQBR")),
                        note="широкий рынок — ETF на индексы Мосбиржи",
                        bt_proxy=("BENCH", "TQBR")),
        ),
    ),
}


def list_presets() -> list[dict]:
    return [{"key": p.key, "title": p.title, "note": p.note,
             "classes": [{"label": c.label,
                          "weight_pct": round(c.weight * 100, 2),
                          "note": c.note} for c in p.classes]}
            for p in PRESETS.values()]


def _ofz_picks(session: Session, ofz: dict, take: int,
               today: dt.date) -> list[tuple[str, str]]:
    stmt = (sa.select(m.BondCatalog.ticker)
            .where(m.BondCatalog.class_code == "TQOB",
                   m.BondCatalog.tradable.is_(True),
                   m.BondCatalog.perpetual.is_(False),
                   m.BondCatalog.currency == "RUB",
                   m.BondCatalog.maturity.is_not(None)))
    if ofz.get("min_years"):
        stmt = stmt.where(m.BondCatalog.maturity >= today
                          + dt.timedelta(days=int(ofz["min_years"] * 365)))
    if ofz.get("max_years"):
        stmt = stmt.where(m.BondCatalog.maturity <= today
                          + dt.timedelta(days=int(ofz["max_years"] * 365)))
    stmt = (stmt.order_by(m.BondCatalog.liquidity.desc(),
                          sa.desc(m.BondCatalog.issue_size),
                          sa.desc(m.BondCatalog.maturity))
            .limit(take))
    return [(t, "TQOB") for t in session.scalars(stmt) if t]


def buy_targets(session: Session, key: str,
                today: dt.date | None = None) -> dict | None:
    """Инструменты докупки по классам пресета: {class_label: [(ticker, cc, w)]},
    где w — доля класса на это имя. Пусто у класса — нечем докупать (нет ОФЗ)."""
    p = PRESETS.get(key)
    if p is None:
        return None
    today = today or dt.date.today()
    out: dict[str, list[tuple[str, str, float]]] = {}
    for c in p.classes:
        picks: list[tuple[str, str]] = []
        if c.ofz:
            picks = _ofz_picks(session, c.ofz, c.take, today)
        elif c.tickers:
            picks = [c.tickers[0]]
        w = 1.0 / len(picks) if picks else 0.0
        out[c.label] = [(t, cc, w) for t, cc in picks]
    return out


def wanted_instruments(session: Session, key: str,
                       today: dt.date | None = None) -> list[tuple[str, str]]:
    """Все (ticker, class_code), которые пресет хочет докупать — для sync_universe."""
    tg = buy_targets(session, key, today)
    return [(t, cc) for rows in (tg or {}).values() for t, cc, _ in rows]
