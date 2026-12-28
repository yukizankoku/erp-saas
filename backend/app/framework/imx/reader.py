"""Pembaca berkas impor xlsx/csv dengan perlindungan (CORE-IMX-04/05).

Urutan: ukuran berkas → deteksi format → (xlsx) inspeksi zip lalu hitung elemen XML SEBELUM openpyxl
memuat (satu elemen 5 byte bisa menjadi objek ratusan byte) → `read_only=True, data_only=True`
(rumus tidak pernah dievaluasi) → batas baris/ukuran sel.
Nomor baris pada hasil = nomor baris spreadsheet (header = 1).
"""

import csv
import io
import zipfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from xml.parsers import expat

import openpyxl
from openpyxl import load_workbook

from app.framework.errors import ImxError

# openpyxl memakai defusedxml otomatis bila terpasang (anti XXE/billion laughs): wajib aktif.
if not openpyxl.DEFUSEDXML:  # pragma: no cover
    raise RuntimeError("defusedxml must be installed and active for openpyxl")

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
    max_cells: int = 300_000  # seluruh lembar, termasuk sel kosong berformat
    max_other_elements: int = 50_000  # gaya, kolom, gabungan sel, tautan, dst.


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


# Elemen isi lembar & shared strings; masing-masing dibatasi `max_cells`.
_CELL_TAGS = ("row", "c", "v", "f", "is", "t", "si")
_CHUNK = 1 << 16


def _scan_xml(data: bytes, limits: ReaderLimits) -> None:
    """Hitung elemen semua entri tanpa membangun pohon; berhenti begitu melewati batas.

    Nama dan akar entri tidak dipercaya: openpyxl mengikuti relasi (entri apa pun bisa jadi lembar)
    dan tidak memeriksa elemen akar, jadi yang dihitung nama elemennya, di semua entri."""
    counts: Counter[str] = Counter()
    cells = dict.fromkeys(_CELL_TAGS, 0)

    def start(name: str, _attrs: Any) -> None:
        tag = name.rpartition(":")[2]
        if tag in cells:
            cells[tag] += 1
            if cells[tag] > limits.max_cells:
                raise ImxError("imx.too_complex")
            return
        counts[tag] += 1
        counts[""] += 1
        if counts[""] > limits.max_other_elements:
            raise ImxError("imx.too_complex")

    def doctype(*_: Any) -> None:
        raise ImxError("imx.invalid_file")

    largest = before = 0
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            parser = expat.ParserCreate()
            parser.StartElementHandler = start
            parser.StartDoctypeDeclHandler = doctype
            try:
                with zf.open(info) as part:
                    while chunk := part.read(_CHUNK):
                        parser.Parse(chunk, False)
            except expat.ExpatError:
                pass  # bukan XML (gambar) atau rusak: openpyxl berhenti di titik yang sama
            total = sum(cells.values()) + counts[""]
            largest, before = max(largest, total - before), total
    # Tanpa elemen `dimension`, openpyxl membaca tiap lembar sampai habis, dan banyak lembar boleh
    # menunjuk entri yang sama.
    if counts["sheet"] * largest > 10 * limits.max_cells:
        raise ImxError("imx.too_complex")


def _clean_cell(value: Any, limits: ReaderLimits, seen: dict[str, str]) -> Any:
    """Teks dipangkas sekali per teks unik: salinan per sel membuat berkas kecil memakan memori."""
    if not isinstance(value, str):
        return value
    clean = seen.get(value)
    if clean is None:
        if len(value) > limits.max_field_chars:
            raise ImxError("imx.field_too_large")
        clean = seen[value] = value.strip()
    return clean


def _is_blank(values: list[Any]) -> bool:
    return all(v is None or (isinstance(v, str) and not v.strip()) for v in values)


def _read_xlsx(data: bytes, limits: ReaderLimits) -> ParsedFile:
    _inspect_zip(data, limits)
    try:
        _scan_xml(data, limits)
    except ImxError:
        raise
    except Exception as exc:  # entri rusak (CRC, aliran deflate)
        raise ImxError("imx.invalid_file") from exc
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    except Exception as exc:
        raise ImxError("imx.invalid_file") from exc
    try:
        ws = wb["Data"] if "Data" in wb.sheetnames else wb[wb.sheetnames[0]]
        declared = ws.max_row
        if declared is not None and declared > limits.max_rows + 1:
            raise ImxError("imx.too_many_rows")
        # Lebar tetap: `dimension` atau sel di kolom XFD tidak boleh menentukan lebar tiap baris.
        it: Iterator[tuple[Any, ...]] = ws.iter_rows(
            max_row=limits.max_rows + 2, max_col=limits.max_columns + 1, values_only=True
        )
        seen: dict[str, str] = {}
        header: list[str] = []
        rows: list[tuple[int, list[Any]]] = []
        for row_no, raw in enumerate(it, start=1):
            if row_no > limits.max_rows + 1:
                # baris di luar batas hanya ditolak bila ada isinya (sisa baris kosong format)
                if not _is_blank(list(raw)):
                    raise ImxError("imx.too_many_rows")
                continue
            values = [_clean_cell(v, limits, seen) for v in raw]
            while values and values[-1] is None:
                values.pop()
            if len(values) > limits.max_columns:
                raise ImxError("imx.invalid_file")
            if row_no == 1:
                header = ["" if v is None else str(v) for v in values]
                continue
            if _is_blank(values):
                continue
            rows.append((row_no, values))
    except ImxError:
        raise
    except Exception as exc:
        raise ImxError("imx.invalid_file") from exc
    finally:
        wb.close()
    return ParsedFile(header=header, rows=rows)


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
                header = [v.strip() for v in raw]
                continue
            if _is_blank(list(raw)):
                continue
            if len(rows) >= limits.max_rows:
                raise ImxError("imx.too_many_rows")
            rows.append((row_no, list(raw)))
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
    if value is None:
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
        return format(Decimal(repr(value)), "f")
    s = str(value).strip()
    return s or None
