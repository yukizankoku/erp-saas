"""Ekspor baris ke CSV/XLSX (CORE-IMX-02) dengan escape formula & filter kolom (FLS)."""

import csv
import io
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from datetime import date, datetime
from decimal import Decimal
from itertools import chain
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from app.framework.imx.escape import safe_cell, safe_csv_cell
from app.framework.imx.spec import Allowed, SheetSpec

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_MIME = "text/csv; charset=utf-8"


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime | date):
        return value.isoformat()
    return safe_csv_cell(value)  # tipe lain → str() lalu escape


def write_rows_csv(
    spec: SheetSpec,
    rows: Iterable[Mapping[str, Any]],
    *,
    allowed: Allowed,
) -> bytes:
    """CSV UTF-8 ber-BOM (agar Excel membaca UTF-8). Header = label kolom."""
    sheet = spec.restrict(allowed)
    buf = io.StringIO(newline="")
    buf.write("﻿")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([safe_csv_cell(c.label) for c in sheet.columns])
    for row in rows:
        writer.writerow([_csv_value(row.get(c.key)) for c in sheet.columns])
    return buf.getvalue().encode("utf-8")


def _xlsx_cell(ws: Any, value: Any) -> Any:
    cell = WriteOnlyCell(ws)
    if isinstance(value, str):
        cell.value = safe_cell(value)
        cell.data_type = "s"  # selalu string, tidak pernah rumus
    elif isinstance(value, Decimal):
        cell.value = float(value)
        cell.number_format = "General"
    elif value is None:
        cell.value = None
    elif isinstance(value, bool | int | float | datetime | date):
        cell.value = value
    else:
        cell.value = safe_cell(value)
        cell.data_type = "s"
    return cell


def _write_sheet(title: str, rows: Iterable[Sequence[Any]]) -> bytes:
    """Satu sheet streaming. Berkas sementara openpyxl berisi data polos → dihapus bila gagal."""
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(title=title[:31])
    out = io.BytesIO()
    try:
        for row in rows:
            ws.append([_xlsx_cell(ws, value) for value in row])
        wb.save(out)
    except BaseException:
        if ws._writer is not None:
            with suppress(Exception):
                ws.close()
            with suppress(OSError, ValueError):
                ws._writer.cleanup()
        raise
    return out.getvalue()


def write_rows_xlsx(
    spec: SheetSpec,
    rows: Iterable[Mapping[str, Any]],
    *,
    allowed: Allowed,
    title: str = "Data",
) -> bytes:
    """XLSX streaming (openpyxl write_only). String selalu sel bertipe `s`."""
    sheet = spec.restrict(allowed)
    header = [c.label for c in sheet.columns]
    body = ([row.get(c.key) for c in sheet.columns] for row in rows)
    return _write_sheet(title, chain([header], body))


# --- Berkas galat (CORE-IMX-07) -------------------------------------------------------------

ERROR_HEADERS = {"id": ("Baris", "Kolom", "Pesan"), "en": ("Row", "Column", "Message")}


def write_errors_csv(errors: Sequence[tuple[int, str, str]], lang: str = "id") -> bytes:
    """`errors` = (nomor baris, kolom, pesan). Semua sel di-escape."""
    buf = io.StringIO(newline="")
    buf.write("﻿")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(ERROR_HEADERS[lang])
    for row_no, column, message in errors:
        writer.writerow([row_no, safe_csv_cell(column), safe_csv_cell(message)])
    return buf.getvalue().encode("utf-8")


def write_errors_xlsx(errors: Sequence[tuple[int, str, str]], lang: str = "id") -> bytes:
    title = "Errors" if lang == "en" else "Galat"
    return _write_sheet(title, chain([ERROR_HEADERS[lang]], errors))
