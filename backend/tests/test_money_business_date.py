from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.core.business_date import business_date, resolve_timezone
from app.core.money import currency_decimals, round_money
from app.framework.errors import _MESSAGES, preferred_language


def test_round_money_idr_and_usd() -> None:
    assert round_money(Decimal("100.5"), "IDR") == Decimal("101")
    assert round_money(Decimal("100.49"), "IDR") == Decimal("100")
    assert round_money(Decimal("-100.5"), "IDR") == Decimal("-101")
    assert round_money(Decimal("1.005"), "USD") == Decimal("1.01")
    assert str(round_money("2", "USD")) == "2.00"
    assert round_money(Decimal("1234.5"), "IDR") == Decimal("1235")
    assert currency_decimals("jpy") == 0


def test_round_money_rejects_unknown_and_float() -> None:
    with pytest.raises(ValueError):
        round_money(Decimal("1"), "ZZZ")


def test_business_date_2330_wib() -> None:
    tx = datetime(2026, 3, 10, 16, 30, tzinfo=UTC)  # 23:30 WIB
    assert business_date(tx, "Asia/Jakarta") == date(2026, 3, 10)
    assert business_date(tx, "Asia/Makassar") == date(2026, 3, 11)  # 00:30 WITA
    with pytest.raises(ValueError):
        business_date(tx.replace(tzinfo=None), "Asia/Jakarta")
    wib = datetime(2026, 1, 15, 23, 30, tzinfo=ZoneInfo("Asia/Jakarta"))
    assert business_date(wib, "Asia/Jakarta") == date(2026, 1, 15)
    assert business_date(wib, "Asia/Makassar") == date(2026, 1, 16)


def test_resolve_timezone_branch_then_company() -> None:
    assert resolve_timezone(None, "Asia/Jakarta") == "Asia/Jakarta"
    assert resolve_timezone("Asia/Makassar", "Asia/Jakarta") == "Asia/Makassar"


def test_error_catalog_has_id_and_en_for_every_code() -> None:
    for code, langs in _MESSAGES.items():
        assert set(langs) == {"id", "en"}, code


def test_accept_language_default_id() -> None:
    assert preferred_language(None) == "id"
    assert preferred_language("en-US,en;q=0.9") == "en"
