"""Template XLSX impor (CORE-IMX-03): judul, dropdown, contoh, petunjuk id/en, `_meta` kunci."""

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.framework.imx.escape import safe_cell
from app.framework.imx.spec import ColumnSpec, SheetSpec

DATA_SHEET = "Data"
META_SHEET = "_meta"

_HELP: dict[str, dict[str, str]] = {
    "id": {
        "text": "Teks bebas.",
        "int": "Bilangan bulat, mis. 25.",
        "decimal": "Angka desimal dengan titik, mis. 1250.50.",
        "date": "Tanggal format YYYY-MM-DD atau dd/mm/yyyy.",
        "bool": "Ya/Tidak (juga true/false atau 1/0).",
        "choice": "Pilih salah satu: {choices}.",
        "ref": "Kode atau nama data yang dirujuk; harus sudah ada.",
    },
    "en": {
        "text": "Free text.",
        "int": "Whole number, e.g. 25.",
        "decimal": "Decimal number with a point, e.g. 1250.50.",
        "date": "Date as YYYY-MM-DD or dd/mm/yyyy.",
        "bool": "Yes/No (also true/false or 1/0).",
        "choice": "Pick one of: {choices}.",
        "ref": "Code or name of the referenced record; it must already exist.",
    },
}
_TEXT: dict[str, dict[str, str]] = {
    "id": {
        "sheet": "Petunjuk",
        "title": "Petunjuk pengisian impor",
        "required": "Kolom bertanda * wajib diisi untuk data baru.",
        "example": "Baris 2 pada sheet Data adalah contoh: ganti atau hapus sebelum mengimpor.",
        "blank": "Sel kosong tidak mengubah data yang sudah ada.",
        "hidden": "Baris yang disembunyikan atau disaring tetap diimpor.",
        "keys": "Baris dengan {keys} yang sudah ada akan memperbarui data itu.",
        "head": "Kolom|Wajib|Format & keterangan",
        "yes": "Ya",
        "no": "Tidak",
        "list_error": "Pilih nilai dari daftar.",
        "list_title": "Nilai tidak valid",
    },
    "en": {
        "sheet": "Instructions",
        "title": "Import instructions",
        "required": "Columns marked * are required for new records.",
        "example": "Row 2 of the Data sheet is an example: replace or delete it before importing.",
        "blank": "Empty cells leave existing records unchanged.",
        "hidden": "Hidden or filtered rows are imported too.",
        "keys": "Rows whose {keys} already exists update that record.",
        "head": "Column|Required|Format & notes",
        "yes": "Yes",
        "no": "No",
        "list_error": "Pick a value from the list.",
        "list_title": "Invalid value",
    },
}


def _describe(col: ColumnSpec, lang: str) -> str:
    base = _HELP[lang][col.type].format(choices=", ".join(col.choices))
    return f"{base} {col.help}" if col.help else base


def _s(ws: Any, cell: Any, value: Any) -> None:
    """Tulis string sebagai sel teks ter-escape (tidak pernah rumus)."""
    cell.value = safe_cell(value)
    if isinstance(value, str):
        cell.data_type = "s"


def _append(ws: Any, values: list[Any]) -> None:
    ws.append([safe_cell(v) for v in values])
    for cell in ws[ws.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def build_template(spec: SheetSpec, lang: str = "id") -> bytes:
    t = _TEXT[lang]
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = DATA_SHEET
    bold = Font(bold=True)
    for idx, col in enumerate(spec.columns, start=1):
        label = col.label + (" *" if col.required else "")
        cell = ws.cell(row=1, column=idx)
        _s(ws, cell, label)
        cell.font = bold
        example = col.example if col.example is not None else ""
        ex = ws.cell(row=2, column=idx)
        if example:
            _s(ws, ex, example)
        dimension = ws.column_dimensions[get_column_letter(idx)]
        dimension.width = max(14, len(label) + 4)
        if col.type in ("text", "ref"):  # kode "0012" tidak berubah menjadi 12
            dimension.number_format = ex.number_format = "@"
        if col.type == "choice":
            formula = '"' + ",".join(col.choices) + '"'
            if len(formula) <= 255:
                dv = DataValidation(type="list", formula1=formula, allow_blank=not col.required)
                dv.error = t["list_error"]
                dv.errorTitle = t["list_title"]
                ws.add_data_validation(dv)
                dv.add(f"{get_column_letter(idx)}2:{get_column_letter(idx)}1048576")
    ws.freeze_panes = "A2"

    meta = wb.create_sheet(META_SHEET)
    _append(meta, ["key", "label", "type", "required"])
    for col in spec.columns:
        _append(meta, [col.key, col.label, col.type, "1" if col.required else "0"])
    _append(meta, [])
    _append(meta, ["entity", spec.entity])
    meta.sheet_state = "hidden"

    guide = wb.create_sheet(t["sheet"])
    _append(guide, [t["title"]])
    guide["A1"].font = Font(bold=True, size=13)
    for line in ("required", "example", "blank", "hidden"):
        _append(guide, [t[line]])
    if spec.import_keys:
        labels = [c.label for k in spec.import_keys if (c := spec.column(k)) is not None]
        _append(guide, [t["keys"].format(keys=" + ".join(labels))])
    guide.append([])
    _append(guide, list(t["head"].split("|")))
    for c in guide[guide.max_row]:
        c.font = bold
    for col in spec.columns:
        _append(guide, [col.label, t["yes"] if col.required else t["no"], _describe(col, lang)])
    guide.column_dimensions["A"].width = 28
    guide.column_dimensions["C"].width = 80
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
