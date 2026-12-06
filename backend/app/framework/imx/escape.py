"""Pencegahan formula injection (CSV/XLSX injection)."""

from typing import Any

_DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def escape_formula(value: str) -> str:
    """Awali `'` bila sel (setelah spasi awal) dimulai `= + - @ \\t \\r`."""
    stripped = value.lstrip(" ")
    if stripped.startswith(_DANGEROUS):
        return "'" + value
    return value


def safe_cell(value: Any) -> Any:
    """Hanya string yang di-escape; angka (termasuk negatif), bool, None, tanggal tetap."""
    if isinstance(value, str):
        return escape_formula(value)
    return value
