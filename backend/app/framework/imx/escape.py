"""Pencegahan formula injection (CSV/XLSX injection).

Escape bisa dibalik persis: teks yang aslinya sudah berupa `'` + rumus juga diberi `'`, jadi impor
selalu membuang tepat satu kutip dari setiap bagian yang diberi kutip saat ekspor.
"""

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
_QUOTED_SEGMENT = re.compile(r"(?<=[;\t\r\n])'[^;\t\r\n]*")


def _starts_formula(value: str) -> bool:
    """`= + - @ | \\t \\r` setelah membuang whitespace unicode (spasi, NBSP, \\n, BOM, zero-width)
    di depan; karakter pertama di-NFKC (versi full-width)."""
    for ch in value:
        if ch in "\t\r":
            return True
        if ch.isspace() or ch in _STRIP:
            continue
        return ch in _DANGEROUS or unicodedata.normalize("NFKC", ch)[:1] in _DANGEROUS
    return False


def _escape(value: str, quotes: str) -> str:
    return "'" + value if _starts_formula(value.lstrip(quotes)) else value


def _unescape(value: str, quotes: str) -> str:
    return value[1:] if value.startswith("'") and _starts_formula(value.lstrip(quotes)) else value


def escape_formula(value: str) -> str:
    """Awali `'` bila sel akan dibaca sebagai rumus, atau sudah berupa `'` + rumus."""
    return _escape(value, "'")


def unescape_formula(value: str) -> str:
    """Kebalikan `escape_formula`: `'+62811` hasil ekspor kembali menjadi `+62811` saat diimpor.
    Kutip lain (mis. `'t Hart`) adalah isi dan tidak disentuh."""
    return _unescape(value, "'")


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
    # `"` di depan tidak melindungi: `"=1` ditulis `""=1`, dibaca sel kosong lalu rumus.
    return first + "".join(p if i % 2 == 0 else _escape(p, "'\"") for i, p in enumerate(rest))


def unescape_csv_segments(value: str) -> str:
    """Kebalikan escape di tengah nilai CSV (#324). Awal sel tetap dibalik `unescape_formula`."""
    return _QUOTED_SEGMENT.sub(lambda match: _unescape(match[0], "'\""), value)
