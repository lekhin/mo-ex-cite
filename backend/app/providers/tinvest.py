"""T-Invest API via official REST gateway (invest-public-api.tinkoff.ru).

Decision: no gRPC SDK — the official python package `tinkoff-investments`
disappeared from PyPI, and everything we need (read-only) is exposed over REST.
Quotations come as {units: str, nano: int} — converted to Decimal 1:1 here.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any, ClassVar

import httpx

BASE_URL = "https://invest-public-api.tinkoff.ru/rest"
# Full gRPC-gateway service prefix used by the REST contour, e.g.
# /rest/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts
P = "tinkoff.public.invest.api.contract.v1"


def quotation_dec(obj: dict[str, Any] | None) -> Decimal:
    """{"units": "-3", "nano": -500000000} -> Decimal(-3.5)."""
    if not obj:
        return Decimal(0)
    units = int(str(obj.get("units", 0)))
    nano = int(obj.get("nano", 0))
    sign = -1 if (units < 0 or nano < 0) else 1
    return sign * (Decimal(abs(units)) + Decimal(abs(nano)) / Decimal(10**9))


def dec_to_quotation(v: Decimal) -> dict[str, str]:
    total = int(v * Decimal(10**9))
    return {"units": str(total // 10**9), "nano": str(total % 10**9)}


class TInvestError(RuntimeError):
    pass


class TInvestRest:
    """Read-only wrapper. `sandbox=True` only matters for trading methods;
    portfolios in sandbox are virtual, so we use the real contour + read-only token."""

    def __init__(self, token: str, base_url: str = BASE_URL, timeout: float = 30.0,
                 verify: bool | str | None = None):
        if not token:
            raise TInvestError("empty token")
        if verify is None:
            from app.providers.tls import verify_param
            verify = verify_param()
        self._verify = verify is not False
        self._base_url = base_url
        self._timeout = timeout
        self._client = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            timeout=timeout, verify=verify,
        )

    def close(self) -> None:
        self._client.close()

    def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        resp = self._client.post(f"/{P}.{method}", json=payload)
        if resp.status_code != 200:
            raise TInvestError(f"{method}: HTTP {resp.status_code}: {resp.text[:300]}")
        body = resp.json()
        return body.get("payload", body)

    # --- users ---
    def get_accounts(self) -> list[dict[str, Any]]:
        return self._post("UsersService/GetAccounts", {}).get("accounts", [])

    # --- portfolio ---
    def get_portfolio(self, account_id: str) -> dict[str, Any]:
        return self._post("OperationsService/GetPortfolio", {"accountId": account_id})

    def get_cash(self, account_id: str) -> dict[str, Any]:
        """REST contour has no GetCash (gRPC-only); positions reply carries
        cash per currency in `money`."""
        p = self._post("OperationsService/GetPositions", {"accountId": account_id})
        return {"cash": [{"money": m} for m in p.get("money", [])]}

    def get_withdraw_limits(self, account_id: str) -> dict[str, Any]:
        """Сколько можно вывести без продажи бумаг. `limits` — свободный
        остаток кассы по валютам, `blocked` — зарезервированное (гарантийное
        обеспечение, незакрытые расчёты)."""
        p = self._post("BrokerService/GetWithdrawLimits", {"accountId": account_id})

        def total(key: str) -> dict[str, Decimal]:
            out: dict[str, Decimal] = {}
            for mny in p.get(key, []):
                cur = str(mny.get("currency", "")).upper()
                out[cur] = out.get(cur, Decimal(0)) + quotation_dec(mny)
            return out

        return {"limits": total("limits"), "blocked": total("blocked")}

    # --- operations ---
    def get_operations_by_cursor(
        self, account_id: str, from_: dt.datetime, to_: dt.datetime,
        instrument_id: str | None = None, cursor: str | None = None,
        limit: int = 1000,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "accountId": account_id,
            "from": from_.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": to_.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "limit": limit,
        }
        if instrument_id:
            payload["instrumentId"] = instrument_id
        if cursor:
            payload["cursor"] = cursor
        return self._post("OperationsService/GetOperationsByCursor", payload)

    # --- instruments catalog ---
    _ID_TYPES: ClassVar[dict[str, str]] = {
        "figi": "INSTRUMENT_ID_TYPE_FIGI", "ticker": "INSTRUMENT_ID_TYPE_TICKER",
        "uid": "INSTRUMENT_ID_TYPE_UID", "positionUid": "INSTRUMENT_ID_TYPE_POSITION_UID"}

    def get_catalog(self, kind: str, instrument_id: dict[str, str],
                    with_state: bool = True,
                    class_code: str | None = None) -> dict[str, Any]:
        """Any instrument by {figi|ticker|uid|positionUid}; returns a flat dict
        shaped for jobs.ensure_instrument. Ticker lookups need a `classCode`
        (T-API requirement); defaults to the MOEX main stock board."""
        (key, val), = instrument_id.items()
        payload: dict[str, Any] = {"id": val, "idType": self._ID_TYPES[key]}
        if key == "ticker":
            payload["classCode"] = class_code or "TQBR"
        p = self._post("InstrumentsService/GetInstrumentBy", payload)
        return _normalize_instrument(p.get("instrument", {}))

    def get_bonds_catalog(self) -> list[dict[str, Any]]:
        """Все облигации брокерского каталога одним запросом: с рейтингами
        (АКРА/Эксперт РА), флагами замещающих/субординированных и пр."""
        p = self._post("InstrumentsService/Bonds", {"with_state": True})
        return p.get("instruments", [])

    @staticmethod
    def _ts(d: dt.date, end_of_day: bool = False) -> str:
        """T-API принимает только полный ISO-timestamp (дата без времени -> 400)."""
        t = "23:59:59" if end_of_day else "00:00:00"
        return f"{d.isoformat()}T{t}.000Z"

    def _events_windowed(self, method: str, figi: str, from_: dt.date,
                         to_: dt.date) -> list[dict[str, Any]]:
        """GetBondCoupons/GetDividends: окна не длиннее года, иначе HTTP 400."""
        out: list[dict[str, Any]] = []
        start = from_
        while start <= to_:
            end = min(to_, start + dt.timedelta(days=355))
            p = self._post(f"InstrumentsService/{method}", {
                "figi": figi, "from": self._ts(start), "to": self._ts(end, True)})
            out.extend(p.get("events") or p.get("dividends") or [])
            start = end + dt.timedelta(days=1)
        return out

    def get_bond_coupons(self, figi_or_uid: dict[str, str],
                         from_: dt.date, to_: dt.date) -> list[dict[str, Any]]:
        """Расписание купонов; uid-only инструменты пропускаются."""
        figi = figi_or_uid.get("figi")
        return self._events_windowed("GetBondCoupons", figi, from_, to_) if figi else []

    def get_dividends(self, figi_or_uid: dict[str, str],
                      from_: dt.date, to_: dt.date) -> list[dict[str, Any]]:
        """Реестры дивидендов (createdBy default — будущие и прошедшие)."""
        figi = figi_or_uid.get("figi")
        return self._events_windowed("GetDividends", figi, from_, to_) if figi else []

    def get_accrued_interests(self, figi: str) -> list[dict[str, Any]]:
        """Полная история НКД бумаги: [{date: date, value: Decimal/шт,
        nominal: Decimal}] — есть даже для «витринных» облигаций, у которых
        GetBondCoupons/GetBondBy отдают 400/404."""
        if not figi:
            return []
        p = self._post("InstrumentsService/GetAccruedInterests", {"figi": figi})
        rows = []
        for r in p.get("accruedInterests", p.get("accruedInts", [])):
            d = (r.get("date") or "")[:10]
            try:
                day = dt.date.fromisoformat(d)
            except ValueError:
                continue
            rows.append({"date": day, "value": quotation_dec(r.get("value")),
                         "nominal": quotation_dec(r.get("nominal"))})
        rows.sort(key=lambda r: r["date"])
        return rows

    # --- market data ---
    _INTERVALS: ClassVar[dict[str, str]] = {
        "1d": "CANDLE_INTERVAL_DAY", "interval_d": "CANDLE_INTERVAL_DAY",
        "1h": "CANDLE_INTERVAL_HOUR", "1wk": "CANDLE_INTERVAL_WEEK",
        "1mo": "CANDLE_INTERVAL_MONTH",
    }

    def get_last_prices(self, figis: list[str]) -> list[dict[str, Any]]:
        return self._post("MarketDataService/GetLastPrices",
                          {"figi": figis}).get("lastPrices", [])

    def get_candles(self, figi: str, interval: str, from_: dt.datetime,
                    to_: dt.datetime) -> list[dict[str, Any]]:
        """GetCandles отдаёт не более 1000 свечей за запрос — для дневной
        истории на несколько лет нужен пошаговый опрос окнами."""
        step = dt.timedelta(days=800)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        start = from_
        while start < to_:
            end = min(start + step, to_)
            p = self._post("MarketDataService/GetCandles", {
                "figi": figi, "interval": self._INTERVALS.get(interval, interval),
                "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "to": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
            candles = p.get("candles", [])
            for c in candles:
                t = c.get("time", "")
                if t and t not in seen:
                    seen.add(t)
                    out.append(c)
            if len(candles) >= 1000:      # окно плотнее шага — режем мельче
                step = dt.timedelta(days=max(step.days // 2, 1))
            else:
                start = end
        return out


def _normalize_instrument(inst: dict[str, Any]) -> dict[str, Any]:
    """contract.v1 instrument -> flat dict used by jobs.ensure_instrument."""
    out: dict[str, Any] = {
        "figi": inst.get("figi"),
        "uid": inst.get("uid") or inst.get("positionUid"),
        "positionUid": inst.get("positionUid"),
        "isin": inst.get("isin"),
        "ticker": inst.get("ticker"),
        "classCode": inst.get("classCode"),
        "kind": inst.get("instrumentType"),   # share | bond | etf | currency ...
        "currency": (inst.get("currency") or "").upper() or None,
        "lot": inst.get("lot"),
        "name": inst.get("name"),
    }
    for src, dst in (("maturity", "maturityDate"), ("offerDate", "offerDate"),
                     ("issueDate", "issueDate")):
        v = inst.get(src)
        if isinstance(v, dict):
            if "seconds" in v:   # protobuf Timestamp {seconds, nanos}
                v = dt.datetime.fromtimestamp(int(v["seconds"]), dt.UTC) \
                    .date().isoformat()
            else:
                v = v.get("value") or v.get("stringValue") or v.get("string_value")
        if v:
            out[dst] = str(v)
    if inst.get("nominal"):
        out["nominal"] = inst["nominal"]      # MoneyValue -> quotation_dec() later
    return out
