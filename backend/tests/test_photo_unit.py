"""Pembersih JPEG foto profil (#65): metadata dibuang, berkas rusak atau berlebihan ditolak."""

import time

import pytest
from fastapi import Request

from app.modules.auth.controllers import _photo_body
from app.modules.auth.errors import PhotoInvalid, PhotoTooLarge
from app.modules.auth.photos import MAX_PHOTO_BYTES, MAX_PHOTO_SIDE, clean_photo
from tests.photo_samples import BASELINE, GPS, PROGRESSIVE, segment, with_frame, with_metadata

SOS = b"\xff\xda"


@pytest.mark.parametrize("jpeg", [BASELINE, PROGRESSIVE])
def test_metadata_and_trailing_data_are_dropped(jpeg: bytes) -> None:
    clean = clean_photo(with_metadata(jpeg))
    assert GPS not in clean and b"Exif" not in clean and b"JFIF" not in clean
    assert clean == clean_photo(jpeg) == clean_photo(clean)
    # Data gambar tidak tersentuh: dari tabel kuantisasi pertama sampai EOI sama persis.
    assert clean == jpeg[:2] + jpeg[jpeg.index(b"\xff\xdb") :]


def test_metadata_between_scans_is_dropped() -> None:
    second = PROGRESSIVE.index(SOS, PROGRESSIVE.index(SOS) + 2)
    dirty = PROGRESSIVE[:second] + segment(0xE1, GPS) + PROGRESSIVE[second:]
    assert clean_photo(dirty) == clean_photo(PROGRESSIVE)


def test_side_limit_is_inclusive() -> None:
    clean_photo(with_frame(BASELINE, MAX_PHOTO_SIDE, MAX_PHOTO_SIDE))
    for height, width in ((MAX_PHOTO_SIDE + 1, 8), (8, MAX_PHOTO_SIDE + 1), (0, 8), (8, 0)):
        with pytest.raises(PhotoInvalid):
            clean_photo(with_frame(BASELINE, height, width))


_FRAME = BASELINE.index(b"\xff\xc0")
_FRAME_END = _FRAME + 2 + 17
_SCAN = BASELINE.index(SOS)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff\xd8",
        b"\xff\xd8\xff\xd9",
        b"\x89PNG\r\n\x1a\n" + BASELINE,
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        BASELINE[:-2],  # tanpa EOI
        BASELINE[: _SCAN + 4],  # terpotong di header scan
        BASELINE[:2] + segment(0xC9, b"\x08" + bytes(9)) + BASELINE[2:],  # tipe frame lain
        BASELINE[:2] + b"\xff\xe1\xff\xff" + BASELINE[2:],  # panjang melewati akhir berkas
        BASELINE[:2] + b"\xff\xe1\x00\x01" + BASELINE[2:],  # panjang tidak masuk akal
        BASELINE[:_FRAME] + BASELINE[_SCAN:],  # scan tanpa frame
        BASELINE[:_SCAN] + BASELINE[_FRAME:],  # dua frame
        BASELINE[:-2] + BASELINE[_SCAN:-2] * 20 + BASELINE[-2:],  # terlalu banyak scan
        BASELINE[:-2] + BASELINE[_FRAME:_FRAME_END] + BASELINE[-2:],  # frame kedua setelah scan
        BASELINE[:_FRAME]
        + segment(0xC0, BASELINE[_FRAME + 4 : _FRAME_END] + b"\x00")
        + BASELINE[_FRAME_END:],  # panjang frame tidak cocok dengan komponennya
        BASELINE[:_SCAN] + segment(0xDA, b"") + BASELINE[-2:],  # header scan kosong
        BASELINE.replace(b"\xff\xc0\x00\x11\x08", b"\xff\xc0\x00\x11\x0c"),  # 12 bit
    ],
)
def test_anything_but_a_complete_small_jpeg_is_rejected(data: bytes) -> None:
    with pytest.raises(PhotoInvalid):
        clean_photo(data)


def test_size_limit_and_worst_case_time() -> None:
    padding = MAX_PHOTO_BYTES - len(BASELINE)
    for filler in (b"\xff", b"\xff\x00", b"\x00"):
        started = time.perf_counter()
        body = (filler * padding)[:padding]
        clean_photo(BASELINE[:-2] + body + BASELINE[-2:])
        assert time.perf_counter() - started < 1  # linear, bukan kuadratik
    with pytest.raises(PhotoTooLarge):
        clean_photo(BASELINE + bytes(padding + 1))


async def test_dropped_connection_is_an_invalid_photo_not_a_server_error() -> None:
    messages = [
        {"type": "http.request", "body": BASELINE[:10], "more_body": True},
        {"type": "http.disconnect"},
    ]

    async def receive() -> dict[str, object]:
        return messages.pop(0)

    with pytest.raises(PhotoInvalid):
        await _photo_body(Request({"type": "http", "method": "PUT", "headers": []}, receive))
