"""Presisi mata uang ISO 4217 (subset umum) & pembulatan uang (PRD §7.17).

Tanpa float: semua perhitungan memakai `Decimal`. Cermin frontend: packages/i18n/src/currency.ts.
"""

from decimal import ROUND_HALF_UP, Decimal

CURRENCY_DECIMALS: dict[str, int] = {
    "IDR": 0, "USD": 2, "EUR": 2, "SGD": 2, "JPY": 0, "MYR": 2, "CNY": 2,
    "GBP": 2, "AUD": 2, "HKD": 2, "THB": 2, "KRW": 0, "INR": 2, "VND": 0,
    "PHP": 2, "SAR": 2, "AED": 2, "CHF": 2, "NZD": 2, "CAD": 2, "BHD": 3, "KWD": 3,
}  # fmt: skip


def currency_decimals(code: str) -> int:
    try:
        return CURRENCY_DECIMALS[code.upper()]
    except KeyError:
        raise ValueError(f"unknown currency: {code!r}") from None


def round_money(value: Decimal | str | int, currency: str) -> Decimal:
    """Bulatkan ke presisi mata uang dengan ROUND_HALF_UP (IDR 0 desimal, USD 2)."""
    if isinstance(value, float):  # pragma: no cover - penjaga tipe saat runtime
        raise TypeError("float is not allowed for money")
    quantum = Decimal(1).scaleb(-currency_decimals(currency))
    return Decimal(value).quantize(quantum, rounding=ROUND_HALF_UP)
