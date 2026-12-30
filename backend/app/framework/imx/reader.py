"""Pembaca berkas impor xlsx/csv dengan perlindungan (CORE-IMX-04/05).

Urutan: ukuran berkas → deteksi format → (xlsx) inspeksi zip → baca satu lembar lewat `xlsx.py`
(bukan openpyxl; rumus tidak pernah dievaluasi) → batas baris/ukuran sel.
Nomor baris pada hasil = nomor baris spreadsheet (header = 1).
"""

import csv
import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.framework.errors import ImxError
from app.framework.imx.escape import unescape_csv_segments, unescape_formula
from app.framework.imx.xlsx import UNCALCULATED, read_sheet

# Set-once; batas panjang sel ditegakkan sendiri setelah membaca (tidak diubah per panggilan).
_CSV_FIELD_HARD_LIMIT = 1_048_576
csv.field_size_limit(_CSV_FIELD_HARD_LIMIT)


@dataclass(frozen=True)
class ReaderLimits:
    max_file_bytes: int = 10 * 1024 * 1024
    max_zip_entries: int = 200
    max_uncompressed_bytes: int = 100 * 1024 * 1024
    max_compression_ratio: float = 100.0
    max_rows: int = 5000
    max_columns: int = 200
    max_field_chars: int = 32_767  # batas sel Excel
    max_elements: int = 2_500_000  # elemen XML yang dibaca (satu sel berisi = 2, teksnya 2 lagi)


DEFAULT_LIMITS = ReaderLimits()


@dataclass(frozen=True)
class ParsedFile:
    header: list[str]
    # (nomor baris spreadsheet, nilai sel)
    rows: list[tuple[int, list[Any]]]


def _inspect_zip(data: bytes, limits: ReaderLimits) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ImxError("imx.invalid_file") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > limits.max_zip_entries:
            raise ImxError("imx.zip_bomb")
        total = 0
        for info in infos:
            if info.flag_bits & 0x1:  # terenkripsi
                raise ImxError("imx.invalid_file")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ImxError("imx.invalid_file")
            total += info.file_size
            if total > limits.max_uncompressed_bytes:
                raise ImxError("imx.zip_bomb")
            if info.file_size and (
                info.compress_size == 0
                or info.file_size / info.compress_size > limits.max_compression_ratio
            ):
                raise ImxError("imx.zip_bomb")
        if "[Content_Types].xml" not in zf.namelist():
            raise ImxError("imx.invalid_file")


def _is_blank(values: list[Any]) -> bool:
    return all(v is None or (isinstance(v, str) and not v.strip()) for v in values)


def _read_xlsx(data: bytes, limits: ReaderLimits) -> ParsedFile:
    _inspect_zip(data, limits)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            rows = read_sheet(
                zf,
                preferred="Data",  # lembar isian template
                max_rows=limits.max_rows,
                max_columns=limits.max_columns,
                max_chars=limits.max_field_chars,
                max_elements=limits.max_elements,
            )
    except ImxError:
        raise
    except Exception as exc:  # XML rusak, bagian hilang, CRC salah, nilai sel tidak sah
        raise ImxError("imx.invalid_file") from exc
    has_header = bool(rows) and rows[0][0] == 1
    header = [cell_to_text(v) or "" for v in rows[0][1]] if has_header else []
    return ParsedFile(header=header, rows=rows[1:] if has_header else rows)


def _read_csv(data: bytes, limits: ReaderLimits) -> ParsedFile:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImxError("imx.invalid_file") from exc
    if "\x00" in text:
        raise ImxError("imx.invalid_file")
    first_line = text.split("\n", 1)[0]
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header: list[str] = []
    rows: list[tuple[int, list[Any]]] = []
    try:
        for row_no, raw in enumerate(reader, start=1):
            if len(raw) > limits.max_columns:
                raise ImxError("imx.invalid_file")
            if any(len(v) > limits.max_field_chars for v in raw):
                raise ImxError("imx.field_too_large")
            if row_no == 1:
                header = [cell_to_text(unescape_csv_segments(v)) or "" for v in raw]
                continue
            if _is_blank(list(raw)):
                continue
            if len(rows) >= limits.max_rows:
                raise ImxError("imx.too_many_rows")
            rows.append((row_no, [unescape_csv_segments(v) for v in raw]))
    except csv.Error as exc:
        raise ImxError("imx.field_too_large") from exc
    return ParsedFile(header=header, rows=rows)


def parse_upload(
    data: bytes, *, filename: str = "", limits: ReaderLimits = DEFAULT_LIMITS
) -> ParsedFile:
    """Parse bytes xlsx/csv. Format dari isi (magic `PK`); nama berkas hanya petunjuk csv."""
    if len(data) > limits.max_file_bytes:
        raise ImxError("imx.file_too_large", 413)
    if data[:4] == b"PK\x03\x04":
        return _read_xlsx(data, limits)
    if data[:4] in (b"\xd0\xcf\x11\xe0",) or data[:5] == b"%PDF-":
        raise ImxError("imx.unsupported_format")  # .xls lama / PDF
    if filename.lower().endswith((".csv", ".txt")) or not filename:
        return _read_csv(data, limits)
    raise ImxError("imx.unsupported_format")


def cell_to_text(value: Any) -> str | None:
    """Sel mentah → string kanonik untuk validasi (None bila kosong)."""
    if value is None or value is UNCALCULATED:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return (
            value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
        )
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        # 15 digit seperti yang ditampilkan Excel: 1001.0 → 1001, 0.30000000000000004 → 0.3.
        return format(Decimal(format(value, ".15g")).normalize(), "f") if value else "0"
    s = unescape_formula(str(value).strip()).strip()
    return s or None
