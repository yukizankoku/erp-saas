"""Unit mata uang & kurs: kuantisasi kurs, daftar error, model & manifest (ADR 0016)."""

from decimal import Decimal

from app.core.db import Base
from app.core.money import CURRENCY_DECIMALS
from app.modules.currency.errors import InvalidRate, RateNotFound, UnknownCurrency
from app.modules.currency.service import quantize_rate
from app.modules.registry import module_registry


def test_quantize_rate_is_ten_decimals_half_even() -> None:
    assert quantize_rate(Decimal("1") / Decimal("3")) == Decimal("0.3333333333")
    assert quantize_rate(Decimal("0.00000000005")) == Decimal("0")  # setengah → genap
    assert quantize_rate(Decimal("0.00000000015")) == Decimal("0.0000000002")
    assert str(quantize_rate(Decimal("16000"))) == "16000.0000000000"


def test_error_codes_are_unprocessable_and_have_messages() -> None:
    from app.framework.errors import _MESSAGES

    for err in (RateNotFound, InvalidRate, UnknownCurrency):
        assert err.status_code == 422 and err.code in _MESSAGES
    assert RateNotFound.code == "currency.rate_not_found"


def test_models_columns_and_registry() -> None:
    rates = Base.metadata.tables["exchange_rates"]
    assert rates.c.rate.type.precision == 20 and rates.c.rate.type.scale == 10  # type: ignore[attr-defined]
    assert "tenant_id" in rates.c and "tenant_id" not in Base.metadata.tables["currencies"].c
    assert module_registry.get("currency") is not None
    assert {"IDR", "USD"} <= set(CURRENCY_DECIMALS)
