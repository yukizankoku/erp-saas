"""Pencegahan formula injection (CSV/XLSX injection)."""

import re
import unicodedata
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

_DANGEROUS = ("=", "+", "-", "@", "\t", "\r", "|")
_STRIP = "\ufeff\u200b\u200c\u200d\u2060"
# Karakter yang tidak sah di XML 1.0: openpyxl menolaknya atau Excel menganggap berkas rusak.
_UNPRINTABLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
# Pemisah yang bisa memulai sel baru di Excel ber-locale `;` (mis. Indonesia) walau nilai dikutip.
_CSV_BREAK = re.compile(r"([;\t\r\n])")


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


def unescape_formula(value: str) -> str:
    """Kebalikan `escape_formula`: `'+62811` hasil ekspor kembali menjadi `+62811` saat diimpor.
    Kutip lain (mis. `'t Hart`) adalah isi dan tidak disentuh."""
    bare = value[1:]
    return bare if value.startswith("'") and escape_formula(bare) != bare else value


def safe_cell(value: Any) -> Any:
    """String di-escape dan dibersihkan dari karakter kontrol; angka (termasuk negatif), bool, None,
    tanggal tetap; tipe lain → str."""
    if value is None or isinstance(value, bool | int | float | Decimal | datetime | date | time):
        return value
    return escape_formula(_UNPRINTABLE.sub("", value if isinstance(value, str) else str(value)))


def safe_csv_cell(value: Any) -> Any:
    """`safe_cell` + escape di tengah nilai.

    Excel berpemisah `;` tidak mengenali tanda kutip mulai kolom kedua, jadi `Cabang;=cmd` atau
    baris baru di dalam nilai memulai sel baru."""
    cell = safe_cell(value)
    if not isinstance(cell, str) or _CSV_BREAK.search(cell) is None:
        return cell
    first, *rest = _CSV_BREAK.split(cell)
    return first + "".join(p if i % 2 == 0 else _escape_segment(p) for i, p in enumerate(rest))


def _escape_segment(value: str) -> str:
    """Kutip di depan tidak melindungi: `"=1` ditulis `""=1`, dibaca sel kosong lalu rumus."""
    bare = value.lstrip('"')
    return "'" + value if escape_formula(bare) != bare else value
