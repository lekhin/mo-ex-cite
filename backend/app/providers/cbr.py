"""CBR daily FX rates (official XML, windows-1251)."""
from __future__ import annotations

import datetime as dt
import xml.etree.ElementTree as ET
from decimal import Decimal

import httpx

URL = "https://www.cbr.ru/scripts/XML_daily.asp"


def get_rates(date: dt.date, timeout: float = 20.0) -> dict[str, Decimal]:
    """{'USD': Decimal('98.5'), ...} — RUB per 1 unit of currency."""
    from app.providers.tls import verify_param
    resp = httpx.get(URL, params={"date_req": date.strftime("%d.%m.%Y")},
                     timeout=timeout, follow_redirects=True,
                     verify=verify_param())
    resp.raise_for_status()
    root = ET.fromstring(resp.content.decode("windows-1251"))
    out: dict[str, Decimal] = {"RUB": Decimal(1)}
    for v in root.findall("Valute"):
        code = v.findtext("CharCode") or ""
        nominal = int(v.findtext("Nominal") or "1")
        value = Decimal((v.findtext("Value") or "0").replace(",", "."))
        out[code] = value / nominal
    return out
