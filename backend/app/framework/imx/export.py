"""Ekspor baris ke CSV/XLSX (CORE-IMX-02) dengan escape formula & filter kolom (FLS)."""

import csv
import io
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from app.framework.imx.escape import safe_cell
from app.framework.imx.spec import SheetSpec

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_MIME = "text/csv; charset=utf-8"


def _columns(spec: SheetSpec, allowed: Collection[str] | None) -> SheetSpec:
    # `allowed=None` = tanpa pembatasan eksplisit; set kosong tetap berarti tanpa kolom.
    return spec if allowed is None else spec.restrict(allowed)


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime | date):
        return value.isoformat()
    return safe_cell(value)


def write_rows_csv(
    spec: SheetSpec,
    rows: Iterable[Mapping[str, Any]],
    allowed: Collection[str] | None = None,
) -> bytes:
    """CSV UTF-8 ber-BOM (agar Excel membaca UTF-8). Header = label kolom."""
    sheet = _columns(spec, allowed)
    buf = io.StringIO(newline="")
    buf.write("﻿")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([safe_cell(c.label) for c in sheet.columns])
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
    else:
        cell.value = value
    return cell


def write_rows_xlsx(
    spec: SheetSpec,
    rows: Iterable[Mapping[str, Any]],
    allowed: Collection[str] | None = None,
    *,
    title: str = "Data",
) -> bytes:
    """XLSX streaming (openpyxl write_only). String selalu sel bertipe `s`."""
    sheet = _columns(spec, allowed)
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(title=title[:31])
    ws.append([_xlsx_cell(ws, c.label) for c in sheet.columns])
    for row in rows:
        ws.append([_xlsx_cell(ws, row.get(c.key)) for c in sheet.columns])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# --- Berkas galat (CORE-IMX-07) -------------------------------------------------------------

ERROR_HEADERS = ("Baris", "Kolom", "Pesan")


def write_errors_csv(errors: Sequence[tuple[int, str, str]]) -> bytes:
    """`errors` = (nomor baris, kolom, pesan). Semua sel di-escape."""
    buf = io.StringIO(newline="")
    buf.write("﻿")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(ERROR_HEADERS)
    for row_no, column, message in errors:
        writer.writerow([row_no, safe_cell(column), safe_cell(message)])
    return buf.getvalue().encode("utf-8")


def write_errors_xlsx(errors: Sequence[tuple[int, str, str]]) -> bytes:
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(title="Galat")
    ws.append([_xlsx_cell(ws, h) for h in ERROR_HEADERS])
    for row_no, column, message in errors:
        ws.append([row_no, _xlsx_cell(ws, column), _xlsx_cell(ws, message)])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
