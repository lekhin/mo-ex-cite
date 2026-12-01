"""MOEX ISS API (free, no keys). Index weights, candles, index history."""
from __future__ import annotations

import datetime as dt
from typing import Any

import httpx

BASE = "https://iss.moex.com"


class MoexIss:
    def __init__(self, timeout: float = 30.0, verify: bool | str | None = None):
        if verify is None:
            from app.providers.tls import verify_param
            verify = verify_param()
        self._verify = verify is not False
        self._client = httpx.Client(
            base_url=BASE, timeout=timeout, verify=verify,
            headers={"User-Agent": "mo-ex-cite/1.0"},
        )

    def close(self) -> None:
        self._client.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            resp = self._client.get(path, params=params)
        except httpx.ConnectError as e:
            if self._verify and "CERTIFICATE" in str(e).upper():
                # network injects self-signed chain: retry unverified for public data
                self._client.close()
                self._verify = False
                self._client = httpx.Client(
                    base_url=BASE, timeout=30.0, verify=False,
                    headers={"User-Agent": "mo-ex-cite/1.0"})
                resp = self._client.get(path, params=params)
            else:
                raise
        resp.raise_for_status()
        return resp.json()

    # --- index constituents & weights ---
    def index_weights(self, index: str, date_from: dt.date, date_to: dt.date,
                      limit: int = 1000) -> list[dict[str, Any]]:
        """Per-date analytics rows: indexid, tradedate, ticker, shortnames,
        secids, weight, tradingsession, trade_session_date. Weekends skipped.
        ISS pages 10 rows by default — paginate until the page is short."""
        rows: list[dict[str, Any]] = []
        d = date_from
        while d <= date_to:
            if d.weekday() < 5:
                start = 0
                while True:
                    data = self._get(
                        f"/iss/statistics/engines/stock/markets/index/analytics/{index}.json",
                        {"date": d.isoformat(), "start": start, "limit": limit},
                    )
                    cols = data["analytics"]["columns"]
                    page = data["analytics"]["data"]
                    rows += [dict(zip(cols, r)) for r in page]
                    if len(page) < limit:
                        break
                    start += len(page)
            d += dt.timedelta(days=1)
        return rows

    # --- daily candles for a stock/bond ---
    def candles_daily(self, sec: str, board: str, date_from: dt.date,
                      date_to: dt.date) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        start = 0
        while True:
            data = self._get(
                f"/iss/history/engines/stock/markets/shares/boards/{board}/securities/{sec}.json",
                {"from": date_from.isoformat(), "to": date_to.isoformat(),
                 "start": start, "limit": 1000},
            )
            hist = data["history"]["data"]
            cols = data["history"]["columns"]
            rows += [dict(zip(cols, r)) for r in hist]
            if len(hist) < 1000:
                break
            start += 1000
        return rows

    # --- security reference card by ISIN/SECID (dates, nominal, coupon freq) ---
    def security_details(self, isin_or_secid: str) -> dict[str, Any]:
        """ISS keeps bond parameters in the `description` key/value section of
        /iss/securities/{ISIN}.json — the one source that covers 'витринные'
        corporate bonds T-API's GetBondBy answers 404 for. Returns parsed
        {mat_date, face_value, face_unit, coupon_freq, issue_size, issue_date}."""
        data = self._get(f"/iss/securities/{isin_or_secid}.json").get("description", {})
        kv = {row[0]: row[2] for row in data.get("data", [])}

        def date(k: str) -> dt.date | None:
            v = kv.get(k)
            return dt.date.fromisoformat(v[:10]) if v else None

        def num(k: str) -> float | None:
            v = kv.get(k)
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        return {
            "mat_date": date("MATDATE"), "issue_date": date("ISSUEDATE"),
            "face_value": num("FACEVALUE") or num("INITIALFACEVALUE"),
            "face_unit": kv.get("FACEUNIT"),
            "coupon_freq": num("COUPONFREQUENCY"),
            "issue_size": num("ISSUESIZE"),
            "name": kv.get("NAME") or kv.get("LATNAME"),
            "issuer": kv.get("ISSUENAME"),
            "has_default": kv.get("HASDEFAULT") == "1",
        }

    # --- index history (e.g. MCFTR benchmark) ---
    def index_history(self, index: str, date_from: dt.date,
                      date_to: dt.date) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        start = 0
        while True:
            data = self._get(
                f"/iss/history/engines/stock/markets/index/boards/SNDX/securities/{index}.json",
                {"from": date_from.isoformat(), "to": date_to.isoformat(),
                 "start": start, "limit": 100},
            )
            hist = data["history"]["data"]
            cols = data["history"]["columns"]
            if not hist:
                break
            rows += [dict(zip(cols, r)) for r in hist]
            start += len(hist)
        return rows
