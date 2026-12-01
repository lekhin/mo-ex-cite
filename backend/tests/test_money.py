from decimal import Decimal

from app.core.money import dec_quotation, from_nano, quotation_dec, to_nano
from app.providers.tinvest import quotation_dec as rest_quotation_dec


def test_nano_roundtrip():
    for v in ["0", "1", "-3.5", "0.000000001", "123456789.123456789"]:
        d = Decimal(v)
        assert from_nano(to_nano(d)) == d


def test_quotation_mapping():
    assert quotation_dec(-3, -500000000) == Decimal("-3.5")
    assert rest_quotation_dec({"units": "-3", "nano": -500000000}) == Decimal("-3.5")
    assert rest_quotation_dec({"units": "100", "nano": 0}) == Decimal(100)
    assert rest_quotation_dec(None) == Decimal(0)


def test_dec_quotation_roundtrip():
    u, n = dec_quotation(Decimal("-3.5"))
    assert quotation_dec(u, n) == Decimal("-3.5")
