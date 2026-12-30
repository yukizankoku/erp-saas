"""Nama yang diisi pelanggan, untuk ditampilkan di luar aplikasi (ADR 0008 §11)."""

import re
import unicodedata

MAX_NAME = 80
NO_NAME = "-"
_SLASHES = re.compile(r" ?:? ?/(?: ?/)+ ?")
# U+3002 dibaca sebagai titik pada nama domain; bentuk titik lain sudah disatukan NFKC.
_JOINING = re.compile(r"([.\u3002:])(?=[^\s.\u3002:,;)\]\"'])")
# Huruf yang tidak terlihat (pengisi Hangul, braille kosong): kategorinya bukan spasi.
_BLANK = frozenset("\u115f\u1160\u2800")


def plain_name(name: str) -> str:
    """Satu baris, tanpa karakter kontrol atau pengubah arah teks, dipotong, dan tidak bisa
    dijadikan tautan web oleh aplikasi email ("https://x.id" → "https x. id", "PT.Maju" →
    "PT. Maju"). Tanpa huruf atau angka = `NO_NAME`, supaya tidak tampil kosong. Bila dibaca orang
    luar, taruh di baris sendiri, jangan di dalam kalimat."""
    folded = unicodedata.normalize("NFKC", name)
    kept = "".join(
        " " if ch == "\\" or ch in _BLANK or unicodedata.category(ch)[0] in "CZ" else ch
        for ch in folded
    )
    apart = _JOINING.sub(r"\1 ", _SLASHES.sub(" ", " ".join(kept.split())))
    cut = " ".join(apart.split())[:MAX_NAME].rstrip()
    return cut if any(ch.isalnum() for ch in cut) else NO_NAME
