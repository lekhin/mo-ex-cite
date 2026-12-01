"""Index tracking: weights tail-cut, drift, coverage."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

ZERO = Decimal(0)


def trim_weights(weights_pct: dict[str, float], coverage: float = 0.95,
                 min_weight_pct: float = 0.0) -> dict[str, float]:
    """Top-N constituents covering >= `coverage` of index weight, tail-cut,
    renormalized to sum 1.0. weights_pct in percent (ISS style).

    min_weight_pct additionally drops anything below the threshold.
    """
    items = [(t, w) for t, w in weights_pct.items() if w > 0 and w >= min_weight_pct]
    items.sort(key=lambda x: x[1], reverse=True)
    total = sum(w for _, w in items)
    if total <= 0:
        return {}
    out: dict[str, float] = {}
    acc = 0.0
    for ticker, w in items:
        out[ticker] = w
        acc += w
        if acc / total >= coverage:
            break
    s = sum(out.values())
    return {t: w / s for t, w in out.items()}


@dataclass
class DriftRow:
    ticker: str
    weight_target: float
    weight_actual: float
    abs_diff: float           # weight_actual - weight_target
    rel_diff: float           # abs_diff / weight_target (inf-safe)
    value_rub: Decimal
    target_value_rub: Decimal


def drift(current_values: dict[str, Decimal], targets: dict[str, float]
          ) -> list[DriftRow]:
    """current_values: ticker -> position value RUB (securities only, cash excluded
    by caller). targets: renormalized weights 0..1."""
    total = sum(current_values.values(), ZERO)
    rows: list[DriftRow] = []
    tickers = set(targets) | {t for t, v in current_values.items() if v > 0}
    for t in sorted(tickers):
        v = current_values.get(t, ZERO)
        wa = float(v / total) if total > 0 else 0.0
        wt = targets.get(t, 0.0)
        rel = (wa - wt) / wt if wt > 0 else float("inf")
        rows.append(DriftRow(
            ticker=t, weight_target=wt, weight_actual=wa,
            abs_diff=wa - wt, rel_diff=rel,
            value_rub=v,
            target_value_rub=(total * Decimal(str(wt))) if total > 0 else ZERO,
        ))
    rows.sort(key=lambda r: abs(r.abs_diff), reverse=True)
    return rows


def coverage_of(current_values: dict[str, Decimal], index_weights_pct: dict[str, float]
                ) -> float:
    """Share of index weight (by weight, % points/100) that the portfolio holds."""
    total_w = sum(index_weights_pct.values())
    if total_w <= 0:
        return 0.0
    held = sum(w for t, w in index_weights_pct.items() if current_values.get(t, ZERO) > 0)
    return held / total_w


#: Именные соответствия привилегованных -> обычные, где суффикс «P» не помогает
#: (родительский тикер не является «тикер минус P»).
PREFERRED_CLASS: dict[str, str] = {
    "BAKHP": "BAKD",   # Башинформсвязь aо
    "TRNP": "TRCP",    # Транснефть
    "RTFTP": "RTFT",   # Ростелеком
    "SFSBP": "SFBT",   # Совкомфлот
}


def share_class_of(ticker: str, known_parents: set[str] | None = None) -> str:
    """Тикер обычной акции для привилегированной (SBERP -> SBER), иначе сам тикер.

    Правило: явный справочник, либо «P» на конце и `ticker[:-1]` присутствует в
    составе индекса (known_parents). GAZP остаётся GAZP: он в составе, а «GAZ»
    — нет, поэтому ложных слияний правило не даёт."""
    if ticker in PREFERRED_CLASS:
        return PREFERRED_CLASS[ticker]
    if ticker.endswith("P") and known_parents and ticker[:-1] in known_parents:
        return ticker[:-1]
    return ticker
