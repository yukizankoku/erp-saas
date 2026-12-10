"""Pencegahan formula injection (CSV/XLSX injection)."""

import unicodedata
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

_DANGEROUS = ("=", "+", "-", "@", "\t", "\r", "|")
_STRIP = "\ufeff\u200b\u200c\u200d\u2060"


def escape_formula(value: str) -> str:
    """Awali `'` bila sel dimulai `= + - @ | \\t \\r` setelah membuang whitespace unicode
    (spasi, NBSP, \\n, BOM, zero-width) di depan; karakter pertama di-NFKC (versi full-width)."""
    for ch in value:
        if ch in "\t\r":
            return "'" + value
        if ch.isspace() or ch in _STRIP:
            continue
        if ch in _DANGEROUS or unicodedata.normalize("NFKC", ch)[:1] in _DANGEROUS:
            return "'" + value
        break
    return value


def safe_cell(value: Any) -> Any:
    """String di-escape; angka (termasuk negatif), bool, None, tanggal tetap; tipe lain → str."""
    if value is None or isinstance(value, bool | int | float | Decimal | datetime | date | time):
        return value
    if isinstance(value, str):
        return escape_formula(value)
    return escape_formula(str(value))
