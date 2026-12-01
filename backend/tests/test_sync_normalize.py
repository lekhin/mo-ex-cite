import datetime as dt
from decimal import Decimal as D

from app.sync.jobs import KIND_MAP, _normalize_op, op_dedupe_hash


def buy_payload():
    return {
        "transactionId": "t1", "tradeDate": "2026-03-05T00:00:00.00Z",
        "date": "2026-03-05T11:33:21.00Z",
        "instrumentType": "share", "figi": "BBG0047NQTK7",
        "instrumentUid": "instrument-uid-1",
        "buyPrice": {"currency": "rub", "units": "100", "nano": 500000000},
        "price": {"currency": "rub", "units": "100", "nano": 500000000},
        "quantity": {"units": "10", "nano": 0},
        "instrumentPrice": {"currency": "rub", "units": "100", "nano": 500000000},
        "payment": {"currency": "rub", "units": "-1060", "nano": -500000000},
        "commission": {"currency": "rub", "units": "-5", "nano": 0},
        "type": "buy",
    }


def test_normalize_buy():
    n = _normalize_op(buy_payload(), account=None)
    assert n["kind"] == "buy"
    assert n["qty"] == D(10)
    assert n["payment"] == D("-1060.5")      # cash out, fee included
    assert n["commission"] if False else n["fee"] == D(5)
    assert n["figi"] == "BBG0047NQTK7"
    assert n["traded_at"].tzinfo is None
    assert n["traded_at"] == dt.datetime(2026, 3, 5, 11, 33, 21)


def test_normalize_skips_canceled_orders():
    """Отменённая заявка — не сделка: payment>0 («возврат») ломал FIFO
    (лоты с отрицательной себестоимостью, П&Л = вся выручка)."""
    p = buy_payload()
    p["state"] = "OPERATION_STATE_CANCELED"
    assert _normalize_op(p, None) is None
    p["state"] = "OPERATION_STATE_EXECUTED"
    assert _normalize_op(p, None) is not None


def test_kind_map_covers_main_api_kinds():
    for k in ("buy", "sell", "dividend", "pay_coupon", "broker_commission",
              "part_repay", "cash_in", "cash_out", "pay_tax"):
        assert k in KIND_MAP, k
    assert KIND_MAP["pay_coupon"] == "coupon"
    assert KIND_MAP["part_repay"] == "amortization"
    assert KIND_MAP["buy_card"] == "deposit"


def test_normalize_sell_and_dividend():
    p = buy_payload() | {"type": "sell", "payment": {"currency": "rub", "units": "990", "nano": 0}}
    assert _normalize_op(p, None)["kind"] == "sell"
    p2 = buy_payload() | {"type": "dividend",
                          "payment": {"currency": "rub", "units": "250", "nano": 0}}
    n = _normalize_op(p2, None)
    assert n["kind"] == "dividend" and n["payment"] == D(250)


def test_normalize_unknown_type_skipped():
    p = buy_payload() | {"type": "copy_margin_to_tsi"}
    assert _normalize_op(p, None) is None


def test_normalize_real_cursor_api_shape():
    """GetOperationsByCursor: prefixed enums, string quantity, MoneyValue
    payment/price/commission (commission negative, excluded from payment)."""
    raw = {
        "id": "86867541496", "parentOperationId": "",
        "date": "2026-11-18T13:55:00.915Z",
        "type": "OPERATION_TYPE_BUY", "state": "OPERATION_STATE_EXECUTED",
        "figi": "TCSM269002S8", "instrumentType": "etf",
        "payment": {"currency": "rub", "units": "-3657", "nano": -720000000},
        "price": {"currency": "rub", "units": "215", "nano": 160000000},
        "commission": {"currency": "rub", "units": "-1", "nano": -460000000},
        "quantity": "17", "quantityDone": "17",
    }
    n = _normalize_op(raw, None)
    assert n["kind"] == "buy"
    assert n["qty"] == D(17)
    assert n["payment"] == D("-3657.72")
    assert n["fee"] == D("1.46")
    assert n["parent_op_id"] == ""
    fee = raw | {"type": "OPERATION_TYPE_BROKER_FEE",
                 "payment": {"currency": "rub", "units": "-1", "nano": -460000000}}
    assert _normalize_op(fee, None)["kind"] == "fee"
    tax = raw | {"type": "OPERATION_TYPE_DIVIDEND_TAX", "quantity": "0",
                 "payment": {"currency": "rub", "units": "-325", "nano": 0}}
    assert _normalize_op(tax, None)["kind"] == "tax"


def test_dedupe_hash_stable_and_sensitive():
    h1 = op_dedupe_hash("acc1", "FIGI", "buy", dt.datetime(2026, 1, 1), D(10), D(-100), "rub")
    h2 = op_dedupe_hash("acc1", "FIGI", "buy", dt.datetime(2026, 1, 1), D(10), D(-100), "rub")
    h3 = op_dedupe_hash("acc1", "FIGI", "buy", dt.datetime(2026, 1, 1), D(10), D(-101), "rub")
    assert h1 == h2 and h1 != h3
