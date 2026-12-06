"""Template XLSX impor (CORE-IMX-03): header, dropdown, contoh, sheet Petunjuk, `_meta` kunci."""

import io

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.worksheet.datavalidation import DataValidation

from app.framework.imx.escape import escape_formula
from app.framework.imx.spec import ColumnSpec, SheetSpec

DATA_SHEET = "Data"
INSTRUCTIONS_SHEET = "Petunjuk"
META_SHEET = "_meta"

_TYPE_HELP = {
    "text": "Teks bebas.",
    "int": "Bilangan bulat, mis. 25.",
    "decimal": "Angka desimal dengan titik, mis. 1250.50.",
    "date": "Tanggal format YYYY-MM-DD atau dd/mm/yyyy.",
    "bool": "Ya/Tidak (juga true/false atau 1/0).",
    "choice": "Pilih salah satu dari daftar dropdown.",
    "ref": "Kode atau nama data yang dirujuk; harus sudah ada.",
}


def _describe(col: ColumnSpec) -> str:
    parts = [_TYPE_HELP[col.type]]
    if col.type == "choice":
        parts.append("Pilihan: " + ", ".join(col.choices) + ".")
    if col.type == "ref":
        parts.append("Dicari berdasarkan " + ("kode." if col.ref_by == "code" else "nama."))
    if col.help:
        parts.append(col.help)
    return " ".join(parts)


def build_template(spec: SheetSpec) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = DATA_SHEET
    bold = Font(bold=True)
    for idx, col in enumerate(spec.columns, start=1):
        label = col.label + (" *" if col.required else "")
        cell = ws.cell(row=1, column=idx, value=label)
        cell.font = bold
        example = col.example if col.example is not None else ""
        ex = ws.cell(row=2, column=idx, value=escape_formula(example) if example else None)
        if example:
            ex.data_type = "s"
        ws.column_dimensions[cell.column_letter].width = max(14, len(label) + 4)
        if col.type == "choice":
            formula = '"' + ",".join(col.choices) + '"'
            if len(formula) <= 255:
                dv = DataValidation(type="list", formula1=formula, allow_blank=not col.required)
                dv.error = "Pilih nilai dari daftar."
                dv.errorTitle = "Nilai tidak valid"
                ws.add_data_validation(dv)
                dv.add(f"{cell.column_letter}2:{cell.column_letter}1048576")
    ws.freeze_panes = "A2"

    meta = wb.create_sheet(META_SHEET)
    meta.append(["key", "label", "type", "required"])
    for col in spec.columns:
        meta.append([col.key, col.label, col.type, "1" if col.required else "0"])
    meta.append([])
    meta.append(["entity", spec.entity])
    meta.sheet_state = "hidden"

    guide = wb.create_sheet(INSTRUCTIONS_SHEET)
    guide.append([f"Petunjuk pengisian impor: {spec.entity}"])
    guide["A1"].font = Font(bold=True, size=13)
    guide.append(
        ["Kolom bertanda * wajib diisi. Baris 2 pada sheet Data adalah contoh; ganti atau hapus."]
    )
    guide.append(
        ["Jangan ubah judul kolom. Isi mulai baris 2 (hapus baris contoh bila tidak dipakai)."]
    )
    guide.append([])
    guide.append(["Kolom", "Wajib", "Format & keterangan"])
    for c in guide[5]:
        c.font = bold
    for col in spec.columns:
        guide.append([col.label, "Ya" if col.required else "Tidak", _describe(col)])
    if spec.import_keys:
        guide.append([])
        guide.append(
            [
                "Kolom kunci: "
                + ", ".join(spec.import_keys)
                + ". Baris yang cocok akan memperbarui data."
            ]
        )
    guide.column_dimensions["A"].width = 28
    guide.column_dimensions["C"].width = 80
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
