"""Foto profil (CORE-IAM-01, #65; ADR 0008 §12): JPEG kecil milik akun global, disimpan di database.

Klien memotong dan mengecilkan foto lebih dulu. Server tidak men-decode gambar: strukturnya
ditelusuri, lalu ditulis ulang tanpa metadata (EXIF bisa memuat lokasi GPS) dan tanpa data
tambahan di belakang gambar.
"""

import re

from fastapi import Response

from app.modules.auth.errors import PhotoInvalid, PhotoTooLarge

MAX_PHOTO_BYTES = 100 * 1024
MAX_PHOTO_SIDE = 512
_MAX_SCANS = 20  # JPEG progresif berscan ribuan memberatkan peramban yang menampilkannya

_SOI, _EOI = b"\xff\xd8", b"\xff\xd9"
_SOF = frozenset({0xC0, 0xC1, 0xC2})  # baseline, extended, progressive
_SOS = 0xDA
_TABLES = frozenset({0xC4, 0xDB, 0xDD})  # Huffman, kuantisasi, interval restart
_DROPPED = frozenset({*range(0xE0, 0xF0), 0xFE})  # APP0-15 (EXIF, XMP, ICC) dan komentar
# Akhir data scan: penanda selain byte isian (FF00), restart (D0-D7), dan pengisi (FF).
_NEXT_MARKER = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")


def clean_photo(data: bytes) -> bytes:
    """JPEG yang sama tanpa metadata; `PhotoInvalid` bila bukan JPEG utuh dalam batas ukuran."""
    if len(data) > MAX_PHOTO_BYTES:
        raise PhotoTooLarge()
    if not data.startswith(_SOI):
        raise PhotoInvalid()
    out = bytearray(_SOI)
    pos, frames, scans = len(_SOI), 0, 0
    while True:
        while data[pos : pos + 2] == b"\xff\xff":  # byte pengisi sebelum penanda
            pos += 1
        if data[pos : pos + 2] == _EOI:
            if frames != 1 or not scans:
                raise PhotoInvalid()
            return bytes(out + _EOI)  # apa pun sesudahnya dibuang
        if len(data) < pos + 4 or data[pos] != 0xFF:
            raise PhotoInvalid()
        marker = data[pos + 1]
        end = pos + 2 + int.from_bytes(data[pos + 2 : pos + 4])
        segment = data[pos:end]
        if len(segment) < 4 or end > len(data):
            raise PhotoInvalid()
        if marker in _SOF:
            frames += 1
            _check_frame(segment)
        elif marker == _SOS:
            scans += 1
            found = _NEXT_MARKER.search(data, end)
            # Header scan: FF DA, panjang(2), jumlah komponen(1), 2 byte per komponen, 3 byte.
            bad_header = len(segment) < 5 or len(segment) != 8 + 2 * segment[4]
            if bad_header or frames != 1 or scans > _MAX_SCANS or found is None:
                raise PhotoInvalid()
            end = found.start()
            segment = data[pos:end]
        elif marker not in _TABLES and marker not in _DROPPED:
            raise PhotoInvalid()
        if marker not in _DROPPED:
            out += segment
        pos = end


def _check_frame(segment: bytes) -> None:
    """Segmen SOF: FF Cx, panjang(2), presisi(1), tinggi(2), lebar(2), jumlah komponen(1), lalu
    3 byte per komponen."""
    if len(segment) < 10 or segment[4] != 8 or segment[9] not in (1, 3):
        raise PhotoInvalid()
    if len(segment) != 10 + 3 * segment[9]:
        raise PhotoInvalid()
    height, width = int.from_bytes(segment[5:7]), int.from_bytes(segment[7:9])
    if not (1 <= height <= MAX_PHOTO_SIDE and 1 <= width <= MAX_PHOTO_SIDE):
        raise PhotoInvalid()


def photo_response(data: bytes) -> Response:
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    return Response(data, media_type="image/jpeg", headers=headers)
