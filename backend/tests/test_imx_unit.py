"""Unit import/export generik (CORE-IMX): tanpa DB."""

import csv
import io
import itertools
import time
import zipfile
from datetime import date
from decimal import Decimal

import defusedxml
import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet._writer import ALL_TEMP_FILES

from app.framework.errors import _MESSAGES, ImxError
from app.framework.imx import reader
from app.framework.imx.export import (
    write_errors_csv,
    write_errors_xlsx,
    write_rows_csv,
    write_rows_xlsx,
)
from app.framework.imx.importer import RowIssue, run_import
from app.framework.imx.reader import ReaderLimits, cell_to_text, parse_upload
from app.framework.imx.spec import ALL_COLUMNS, ColumnSpec, SheetSpec
from app.framework.imx.template import build_template
from app.framework.imx.validate import collect_errors, map_headers, validate_rows

SPEC = SheetSpec(
    entity="Produk",
    columns=(
        ColumnSpec("code", "Kode", required=True, example="P-001"),
        ColumnSpec("name", "Nama Produk", required=True),
        ColumnSpec("qty", "Jumlah", type="int"),
        ColumnSpec("price", "Harga", type="decimal"),
        ColumnSpec("since", "Sejak", type="date"),
        ColumnSpec("active", "Aktif", type="bool"),
        ColumnSpec("kind", "Jenis", type="choice", choices=("barang", "jasa")),
        ColumnSpec("cat", "Kategori", type="ref"),
    ),
    import_keys=("code",),
)


def _xlsx(rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _csv_text(b: bytes) -> str:
    assert b.startswith(b"\xef\xbb\xbf")
    return b.decode("utf-8-sig")


# --- escape / export ------------------------------------------------------------------------

PREFIXES = ["=1+1", "+1", "-1", "@SUM(A1)", "\tx", "\rx", "  =cmd"]


@pytest.mark.parametrize("value", PREFIXES)
def test_csv_escapes_formula_prefixes(value):
    spec = SheetSpec("x", (ColumnSpec("a", "A"),))
    text = _csv_text(write_rows_csv(spec, [{"a": value}], allowed=ALL_COLUMNS))
    assert "'" + value in text


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Cabang;=cmd|'/C calc'!A0;x", "Cabang;'=cmd|'/C calc'!A0;x"),
        ("Jl. Melati 1\n@SUM(A1)", "Jl. Melati 1\n'@SUM(A1)"),
        ("a\t +1", "a\t' +1"),
        ("=1;=2", "'=1;'=2"),
        ("a;\uff1d1", "a;'\uff1d1"),
        ("\x01=1", "'=1"),
        ('Cabang;"=1+1;x', "Cabang;'\"=1+1;x"),
        ('a\n""=1+1;z', 'a\n\'""=1+1;z'),
        ("Jl. Melati 1; RT 2, -", "Jl. Melati 1; RT 2, -"),  # koma aman: nilainya dikutip
    ],
)
def test_csv_escapes_after_separators_inside_a_value(value, expected):
    spec = SheetSpec("x", (ColumnSpec("a", "A"),))
    text = _csv_text(write_rows_csv(spec, [{"a": value}], allowed=ALL_COLUMNS))
    assert list(csv.reader(io.StringIO(text, newline="")))[1] == [expected]
    text = _csv_text(write_errors_csv([(2, "A", value)]))
    assert list(csv.reader(io.StringIO(text, newline="")))[1] == ["2", "A", expected]


def test_xlsx_drops_characters_xml_cannot_hold():
    spec = SheetSpec("x", (ColumnSpec("a", "A\x02"),))
    row = {"a": "a\x00\x0b\x1f\ufffeb\n=c"}
    ws = load_workbook(io.BytesIO(write_rows_xlsx(spec, [row], allowed=ALL_COLUMNS))).active
    assert (ws["A1"].value, ws["A2"].value) == ("A", "ab\n=c")
    assert (
        load_workbook(io.BytesIO(write_errors_xlsx([(2, "a\x01", "b\x01")]))).active["B2"].value
        == "a"
    )


def test_xlsx_failure_leaves_no_temporary_file():
    """Berkas sementara openpyxl memuat data polos."""
    spec = SheetSpec("x", (ColumnSpec("a", "A"),))

    def rows():
        yield {"a": "rahasia"}
        assert len(ALL_TEMP_FILES) == before + 1
        raise RuntimeError("boom")

    before = len(ALL_TEMP_FILES)
    with pytest.raises(RuntimeError, match="boom"):
        write_rows_xlsx(spec, rows(), allowed=ALL_COLUMNS)
    assert len(ALL_TEMP_FILES) == before


@pytest.mark.parametrize("value", PREFIXES)
def test_xlsx_escapes_formula_prefixes_as_string(value):
    spec = SheetSpec("x", (ColumnSpec("a", "A"),))
    wb = load_workbook(io.BytesIO(write_rows_xlsx(spec, [{"a": value}], allowed=ALL_COLUMNS)))
    cell = wb.active["A2"]
    assert cell.data_type == "s"
    # XML menormalkan \r → \n; yang penting awalan `'` ada dan sel bertipe string.
    assert cell.value.startswith("'") and cell.value[1:].strip() == value.strip()


def test_negative_numbers_not_escaped():
    spec = SheetSpec("x", (ColumnSpec("n", "N", type="decimal"),))
    rows = [{"n": -5}, {"n": Decimal("-2.5")}]
    assert "-5" in _csv_text(
        write_rows_csv(spec, rows, allowed=ALL_COLUMNS)
    ) and "'-5" not in _csv_text(write_rows_csv(spec, rows, allowed=ALL_COLUMNS))
    ws = load_workbook(io.BytesIO(write_rows_xlsx(spec, rows, allowed=ALL_COLUMNS))).active
    assert ws["A2"].value == -5 and ws["A2"].data_type == "n"
    assert ws["A3"].value == -2.5


def test_export_fls_fail_closed_and_order():
    rows = [{"code": "A", "name": "N", "price": 1, "secret": "x"}]
    text = _csv_text(write_rows_csv(SPEC, rows, allowed={"name", "code", "unknown"}))
    assert text.splitlines()[0] == "Kode,Nama Produk"  # urutan spec, bukan urutan allowed
    assert "x" not in text
    assert _csv_text(write_rows_csv(SPEC, rows, allowed=set())).strip() == ""
    ws = load_workbook(io.BytesIO(write_rows_xlsx(SPEC, rows, allowed=["price"]))).active
    assert ws.max_column == 1 and ws["A1"].value == "Harga"


def test_restrict_drops_import_keys_when_key_hidden():
    assert SPEC.restrict({"name"}).import_keys == ()
    assert SPEC.restrict({"code", "name"}).import_keys == ("code",)


def test_error_files_escaped():
    errs = [(2, "name", "=HYPERLINK()"), (3, "code", "wajib")]
    ws = load_workbook(io.BytesIO(write_errors_xlsx(errs))).active
    assert [c.value for c in ws[1]] == ["Baris", "Kolom", "Pesan"]
    assert ws["C2"].value == "'=HYPERLINK()" and ws["C2"].data_type == "s"
    assert ws["A3"].value == 3
    text = _csv_text(write_errors_csv(errs))
    assert "2,name,'=HYPERLINK()" in text


# --- template -------------------------------------------------------------------------------


def test_template_structure():
    wb = load_workbook(io.BytesIO(build_template(SPEC)))
    assert wb.sheetnames == ["Data", "_meta", "Petunjuk"]
    assert wb["_meta"].sheet_state == "hidden"
    data = wb["Data"]
    assert data["A1"].value == "Kode *"
    assert data["A2"].value == "P-001"
    dvs = data.data_validations.dataValidation
    assert len(dvs) == 1 and dvs[0].type == "list"
    assert dvs[0].formula1 == '"barang,jasa"'
    assert "G2" in str(dvs[0].sqref)
    guide_text = " ".join(str(c.value) for row in wb["Petunjuk"].iter_rows() for c in row)
    assert "wajib" in guide_text and "YYYY-MM-DD" in guide_text
    keys = [r[0].value for r in wb["_meta"].iter_rows(min_row=2, max_row=3)]
    assert keys == ["code", "name"]


# --- reader ---------------------------------------------------------------------------------


def _code(exc_info) -> str:
    return exc_info.value.code


def test_defusedxml_installed():
    assert defusedxml.__version__


def test_file_size_limit_first():
    with pytest.raises(ImxError) as e:
        parse_upload(b"x" * 11, filename="a.csv", limits=ReaderLimits(max_file_bytes=10))
    assert _code(e) == "imx.file_too_large" and e.value.status_code == 413


def test_zip_bomb_ratio_rejected():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("xl/big.xml", b"0" * 5_000_000)
    assert len(buf.getvalue()) < 20_000
    with pytest.raises(ImxError) as e:
        parse_upload(buf.getvalue(), filename="a.xlsx")
    assert _code(e) == "imx.zip_bomb"


def test_zip_total_size_and_entry_count_rejected():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for i in range(30):
            z.writestr(f"f{i}.xml", "x")
    with pytest.raises(ImxError) as e:
        parse_upload(buf.getvalue(), limits=ReaderLimits(max_zip_entries=10))
    assert _code(e) == "imx.zip_bomb"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("a.xml", "x" * 1000)
    with pytest.raises(ImxError) as e:
        parse_upload(buf.getvalue(), limits=ReaderLimits(max_uncompressed_bytes=500))
    assert _code(e) == "imx.zip_bomb"


_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_SST = "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"


def _with_parts(**parts: str) -> bytes:
    """Workbook wajar dengan beberapa entri diganti/ditambah (`__` = `/`)."""
    named = {f"xl/{k.replace('__', '/')}.xml": v for k, v in parts.items()}
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(_xlsx([["Kode", "Nama"], ["a", "A"]]))) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z,
    ):
        types = src.read("[Content_Types].xml").decode()
        if "sharedStrings" in parts and "sharedStrings" not in types:
            extra = f'<Override PartName="/xl/sharedStrings.xml" ContentType="{_SST}"/></Types>'
            types = types.replace("</Types>", extra)
        z.writestr("[Content_Types].xml", types)
        for name in src.namelist():
            if name != "[Content_Types].xml" and name not in named:
                z.writestr(name, src.read(name))
        for name, content in named.items():
            z.writestr(name, content)
    return out.getvalue()


def _sheet(body: str) -> str:
    return f'<worksheet xmlns="{_MAIN}"><sheetData>{body}</sheetData></worksheet>'


def _workbook(sheets: int) -> str:
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    refs = "".join(f'<sheet name="s{i}" sheetId="{i + 1}" r:id="rId1"/>' for i in range(sheets))
    return f'<workbook xmlns="{_MAIN}" xmlns:r="{rel}"><sheets>{refs}</sheets></workbook>'


@pytest.mark.parametrize(
    "parts",
    [
        # Akar elemen dan awalan namespace tidak menyembunyikan jumlahnya.
        {"styles": "<worksheet><cellXfs>" + "<xf/>" * 101 + "</cellXfs></worksheet>"},
        {"styles": '<x:a xmlns:x="urn:x">' + "<x:xf/>" * 101 + "</x:a>"},
        {"worksheets__sheet1": _sheet("<row>" + "<c/>" * 301 + "</row>")},
        {"sharedStrings": f'<sst xmlns="{_MAIN}">' + "<si/>" * 301 + "</sst>"},
        {"media__image1": _sheet("<row/>" * 301)},  # entri yang tidak dirujuk pun dihitung
        {"workbook": _workbook(20), "worksheets__sheet1": _sheet("<row><c/></row>" * 100)},
    ],
)
def test_xlsx_with_too_many_elements_is_rejected_before_loading(parts, monkeypatch):
    data = _with_parts(**parts)
    monkeypatch.setattr(reader, "load_workbook", lambda *a, **k: pytest.fail("loaded"))
    with pytest.raises(ImxError) as e:
        parse_upload(data, limits=ReaderLimits(max_cells=300, max_other_elements=100))
    assert _code(e) == "imx.too_complex"


def test_xlsx_within_the_element_limits_still_loads():
    limits = ReaderLimits(max_cells=300, max_other_elements=400)
    data = _with_parts(worksheets__sheet1=_sheet("<row><c/></row>" * 200))
    assert parse_upload(data, limits=limits).rows == []
    assert parse_upload(_xlsx([["Kode"], ["a"]]), limits=limits).rows == [(2, ["a"])]


def test_xlsx_with_a_doctype_or_damaged_entry_is_rejected():
    dtd = '<!DOCTYPE a [<!ENTITY b "c">]>' + _sheet("")
    damaged = bytearray(_with_parts(worksheets__sheet1=_sheet("<row/>" * 50)))
    damaged[damaged.index(b"<row/>")] ^= 1  # CRC tidak cocok lagi
    for data in (_with_parts(worksheets__sheet1=dtd), bytes(damaged)):
        with pytest.raises(ImxError) as e:
            parse_upload(data)
        assert _code(e) == "imx.invalid_file"


def test_xlsx_row_width_ignores_the_declared_dimension():
    row = '<row r="{0}"><c r="A{0}"><v>{0}</v></c>{1}</row>'
    far = '<c r="XFD2"><v>1</v></c>'
    body = row.format(1, "") + row.format(2, far)
    sheet = _sheet(body).replace("<sheetData>", '<dimension ref="A1:XFD2"/><sheetData>')
    p = parse_upload(_with_parts(worksheets__sheet1=sheet))
    assert (p.header, p.rows) == (["1"], [(2, [2])])


def test_repeated_text_is_shared_not_copied_per_cell():
    text = "x" * 500 + " "
    sst = f'<sst xmlns="{_MAIN}"><si><t xml:space="preserve">{text}</t></si></sst>'
    cells = "".join(f'<row r="{r}"><c r="A{r}" t="s"><v>0</v></c></row>' for r in (1, 2, 3))
    p = parse_upload(_with_parts(sharedStrings=sst, worksheets__sheet1=_sheet(cells)))
    first, second = p.rows[0][1][0], p.rows[1][1][0]
    assert first == text.strip() and first is second and cell_to_text(first) is first


def test_invalid_and_unsupported_files():
    with pytest.raises(ImxError) as e:
        parse_upload(b"PK\x03\x04garbage", filename="a.xlsx")
    assert _code(e) == "imx.invalid_file"
    with pytest.raises(ImxError) as e:
        parse_upload(b"\xd0\xcf\x11\xe0....", filename="a.xls")
    assert _code(e) == "imx.unsupported_format"
    with pytest.raises(ImxError) as e:
        parse_upload(b"a,b\n1,2", filename="a.json")
    assert _code(e) == "imx.unsupported_format"


def test_xlsx_row_numbers_blank_skipped_and_row_limit():
    data = _xlsx([["Kode", "Nama"], ["a", "A"], [None, None], ["c", "C"]])
    p = parse_upload(data, filename="a.xlsx")
    assert p.header == ["Kode", "Nama"]
    assert [n for n, _ in p.rows] == [2, 4]
    big = _xlsx([["k"]] + [[str(i)] for i in range(6)])
    with pytest.raises(ImxError) as e:
        parse_upload(big, limits=ReaderLimits(max_rows=5))
    assert _code(e) == "imx.too_many_rows"
    assert len(parse_upload(big, limits=ReaderLimits(max_rows=6)).rows) == 6


def test_xlsx_formula_not_evaluated():
    wb = Workbook()
    ws = wb.active
    ws.append(["k", "m"])
    ws.append(["=1+1", "x"])
    out = io.BytesIO()
    wb.save(out)
    p = parse_upload(out.getvalue())
    assert p.rows[0][1][0] is None  # data_only: tanpa nilai cache → None, bukan 2


def test_csv_bom_delimiter_and_limits():
    p = parse_upload("﻿Kode;Nama\r\na;Á\r\n".encode(), filename="a.csv")
    assert p.header == ["Kode", "Nama"] and p.rows == [(2, ["a", "Á"])]
    p = parse_upload(b"Kode,Nama\na,b\n", filename="a.csv")
    assert p.rows == [(2, ["a", "b"])]
    with pytest.raises(ImxError) as e:
        parse_upload(b"k\n1\n2\n3\n", filename="a.csv", limits=ReaderLimits(max_rows=2))
    assert _code(e) == "imx.too_many_rows"
    with pytest.raises(ImxError) as e:
        parse_upload(
            b"k\n" + b"x" * 50 + b"\n", filename="a.csv", limits=ReaderLimits(max_field_chars=10)
        )
    assert _code(e) == "imx.field_too_large"
    with pytest.raises(ImxError) as e:
        parse_upload(b"\xff\xfe\x00", filename="a.csv")
    assert _code(e) == "imx.invalid_file"


def test_error_messages_registered():
    for code in (
        "file_too_large",
        "zip_bomb",
        "too_many_rows",
        "unsupported_format",
        "invalid_file",
    ):
        assert set(_MESSAGES[f"imx.{code}"]) == {"id", "en"}


# --- validate -------------------------------------------------------------------------------


def _validate(rows, header=None, **kw):
    header = header or [
        "kode",
        "NAMA PRODUK *",
        "Jumlah",
        "Harga",
        "Sejak",
        "Aktif",
        "Jenis",
        "Kategori",
    ]
    data = _xlsx([header, *rows])
    parsed = parse_upload(data)
    mapping = map_headers(SPEC, parsed.header, kw.pop("override", None))
    return mapping, validate_rows(SPEC, parsed, mapping, **kw)


def test_mapping_by_key_label_override():
    m = map_headers(
        SPEC, ["kode", " nama_produk *", "Foo", "Harga Satuan"], {"harga satuan": "price"}
    )
    assert m.index_by_key == {"code": 0, "name": 1, "price": 3}
    assert m.unmapped_headers == ["Foo"] and m.missing_required == []
    assert map_headers(SPEC, ["Kode"], None).missing_required == ["name"]


def test_validation_success_and_types():
    _, res = _validate(
        [["A1", "Nama", 3.0, "1250.50", "25/12/2026", "Ya", "JASA", None]],
    )
    r = res[0]
    assert r.ok and r.row_number == 2 and r.action == "create"
    assert r.values == {
        "code": "A1",
        "name": "Nama",
        "qty": 3,
        "price": Decimal("1250.50"),
        "since": date(2026, 12, 25),
        "active": True,
        "kind": "jasa",
    }
    _, res = _validate([["A1", "N", None, None, "2026-01-02", "0", None, None]])
    assert res[0].values["since"] == date(2026, 1, 2) and res[0].values["active"] is False


def test_validation_errors_with_row_numbers():
    _, res = _validate(
        [
            ["A1", "ok", None, None, None, None, None, None],
            [None, "x", "abc", "1,5", "31/02/2026", "mungkin", "lain", None],
        ]
    )
    assert res[0].ok
    bad = res[1]
    assert bad.row_number == 3 and bad.values is None
    cols = [c for c, _ in bad.errors]
    assert cols == ["code", "qty", "price", "since", "active", "kind"]
    assert collect_errors(res) == [
        (3, "code", "required"),
        (3, "qty", "type"),
        (3, "price", "type"),
        (3, "since", "type"),
        (3, "active", "type"),
        (3, "kind", "choice"),
    ]


def test_ref_not_found_and_ambiguous():
    table = {"ELEK": [1], "DUP": [2, 3]}

    def resolver(col, text, values):
        assert values["code"]  # nilai kolom sebelumnya di baris yang sama
        return table.get(text, [])

    _, res = _validate(
        [
            ["A", "n", None, None, None, None, None, "ELEK"],
            ["B", "n", None, None, None, None, None, "NONE"],
            ["C", "n", None, None, None, None, None, "DUP"],
        ],
        resolver=resolver,
    )
    assert res[0].values["cat"] == 1
    assert res[1].errors == [("cat", "not_found")] and res[2].errors == [("cat", "ambiguous")]


def test_action_update_and_duplicate_key():
    _, res = _validate(
        [["A", "n"] + [None] * 6, ["B", "n"] + [None] * 6, ["A", "n"] + [None] * 6],
        exists=lambda k: k["code"] == "B",
    )
    assert [r.action for r in res[:2]] == ["create", "update"]
    assert res[2].errors == [("code", "duplicate")]


# --- importer -------------------------------------------------------------------------------


def _results(bad: bool):
    rows = [["A", "n"] + [None] * 6, ["B", "n"] + [None] * 6]
    if bad:
        rows.append([None, "n"] + [None] * 6)
    _, res = _validate(rows, exists=lambda k: k["code"] == "B")
    return res


async def _import(rows, failing: dict[int, str] | None = None, **kw):
    saved: list[int] = []

    async def save(row):
        if failing and row.row_number in failing:
            return [RowIssue(row.row_number, None, failing[row.row_number])]
        saved.append(row.row_number)
        return []

    limits = {"max_save_failures": 10, "max_issues": 100, "deadline": time.monotonic() + 60} | kw
    return await run_import(rows, save, **limits), saved


async def test_import_stops_when_there_are_too_many_issues():
    out, saved = await _import(_results(True), {2: "a.b"}, max_issues=1)
    assert (out.stopped, out.failed, saved) == ("errors", 1, [])


def test_template_accepts_labels_with_control_characters():
    spec = SheetSpec("x", (ColumnSpec("a", "Na\x01ma", required=True, help="b\x02c"),), ("a",))
    ws = load_workbook(io.BytesIO(build_template(spec)))["Data"]
    assert ws["A1"].value == "Nama *"


async def test_import_counts_actions_and_collects_every_issue():
    out, saved = await _import(_results(True), {3: "record.conflict"})
    assert saved == [2]
    assert (out.total, out.created, out.updated, out.failed) == (3, 1, 0, 2)
    assert out.issues == [RowIssue(3, None, "record.conflict"), RowIssue(4, "code", "required")]
    assert not out.accepted("all_or_nothing") and out.accepted("skip_errors")
    clean, _ = await _import(_results(False))
    assert (clean.created, clean.updated, clean.failed) == (1, 1, 0)
    assert clean.accepted("all_or_nothing") and clean.accepted("skip_errors")


async def test_import_without_a_saved_row_is_never_accepted():
    out, _ = await _import(_results(False), {2: "x", 3: "x"})
    assert not out.accepted("skip_errors")
    empty, _ = await _import([])
    assert not empty.accepted("all_or_nothing") and not empty.accepted("skip_errors")


async def test_import_stops_on_too_many_failures_or_too_much_time():
    out, saved = await _import(_results(False), {2: "x"}, max_save_failures=1)
    assert (out.stopped, saved) == ("errors", []) and not out.accepted("skip_errors")
    out, saved = await _import(_results(False), deadline=time.monotonic() - 1)
    assert (out.stopped, saved) == ("time", []) and not out.accepted("skip_errors")


def test_required_columns_only_matter_for_new_records():
    header = ["Kode", "Jumlah"]
    _, res = _validate([["A", "1"], ["B", "2"]], header, exists=lambda k: k["code"] == "B")
    assert res[0].errors == [("name", "required")]
    assert res[1].ok and res[1].values == {"code": "B", "qty": 2}


def test_defaults_fill_empty_cells_and_unmapped_columns():
    _, res = _validate([["n"]], ["Nama Produk"], defaults={"code": "X"})
    assert res[0].ok and res[0].values == {"code": "X", "name": "n"}


def test_template_and_error_file_in_english():
    wb = load_workbook(io.BytesIO(build_template(SPEC, "en")))
    assert wb.sheetnames == ["Data", "_meta", "Instructions"]
    text = " ".join(str(c.value) for row in wb["Instructions"].iter_rows() for c in row)
    assert "Whole number" in text and "Yes" in text and "wajib" not in text
    ws = load_workbook(io.BytesIO(write_errors_xlsx([(2, "Code", "Required")], "en"))).active
    assert [c.value for c in ws[1]] == ["Row", "Column", "Message"]


# --- security round 1 -----------------------------------------------------------------------


@pytest.mark.parametrize("text", ["1E+1000000", "1e19", "9" * 40, "1" * 70, "NaN", "Infinity"])
def test_numeric_dos_rejected(text):
    _, res = _validate([["A", "n", text, text, None, None, None, None]])
    assert not res[0].ok
    assert {c for c, _ in res[0].errors} == {"qty", "price"}


def test_sparse_xlsx_declared_rows_rejected_fast():
    wb = Workbook()
    ws = wb.active
    ws["A1"] = "k"
    ws["A1048576"] = "x"
    out = io.BytesIO()
    wb.save(out)
    with pytest.raises(ImxError) as e:
        parse_upload(out.getvalue())
    assert _code(e) == "imx.too_many_rows"


def test_blank_rows_count_toward_row_limit():
    wb = Workbook()
    ws = wb.active
    ws.append(["k"])
    for _ in range(3):
        ws.append([None])
    ws.append(["z"])
    out = io.BytesIO()
    wb.save(out)
    with pytest.raises(ImxError) as e:
        parse_upload(out.getvalue(), limits=ReaderLimits(max_rows=3))
    assert _code(e) == "imx.too_many_rows"


def test_template_cells_never_formulas():
    spec = SheetSpec(
        "=evil", (ColumnSpec("a", "=SUM(1)", example="=1+1", help="@x"),), import_keys=()
    )
    wb = load_workbook(io.BytesIO(build_template(spec)))
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str):
                    assert c.data_type == "s" and not c.value.startswith("=")
    assert wb["Data"]["A1"].value == "'=SUM(1)"


@pytest.mark.parametrize("bad", ['a"b', "a,b", "=x", "", "a\nb"])
def test_choice_values_validated(bad):
    with pytest.raises(ValueError):
        ColumnSpec("c", "C", type="choice", choices=("ok", bad))


@pytest.mark.parametrize(
    "value",
    ["\ufeff=1", "\u00a0=1", "\n=1", "\u200b+1", "\uff1d1+1", "|cmd", "\u3000@x"],
)
def test_escape_unicode_variants(value):
    from app.framework.imx.escape import escape_formula

    assert escape_formula(value).startswith("'")


def test_escape_other_types_str():
    from uuid import uuid4

    from app.framework.imx.escape import safe_cell

    u = uuid4()
    assert safe_cell(u) == str(u)

    class Evil:
        def __str__(self) -> str:
            return "=1+1"

    assert safe_cell(Evil()) == "'=1+1"
    spec = SheetSpec("x", (ColumnSpec("a", "A"),))
    ws = load_workbook(
        io.BytesIO(write_rows_xlsx(spec, [{"a": Evil()}], allowed=ALL_COLUMNS))
    ).active
    assert ws["A2"].data_type == "s" and ws["A2"].value == "'=1+1"


def test_allowed_is_required_keyword():
    with pytest.raises(TypeError):
        write_rows_csv(SPEC, [])  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        write_rows_xlsx(SPEC, [])  # type: ignore[call-arg]


def test_map_headers_fls_write_filter():
    m = map_headers(SPEC, ["Kode", "Nama Produk", "Harga"], allowed={"code", "name"})
    assert set(m.index_by_key) == {"code", "name"} and m.unmapped_headers == ["Harga"]
    assert map_headers(SPEC, ["Kode"], allowed=set()).index_by_key == {}


def test_xxe_and_billion_laughs_harmless():
    import openpyxl

    assert openpyxl.DEFUSEDXML
    laughs = (
        '<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;">'
        '<!ENTITY c "&b;&b;&b;&b;&b;">]><worksheet xmlns="http://schemas.openxmlformats.org/'
        'spreadsheetml/2006/main"><sheetData><row r="1"><c t="inlineStr"><is><t>&c;</t></is></c>'
        "</row></sheetData></worksheet>"
    )
    xxe = laughs.replace('<!ENTITY a "aaaaaaaaaa">', '<!ENTITY a SYSTEM "file:///etc/passwd">')
    for bomb in (laughs, xxe):
        src = zipfile.ZipFile(io.BytesIO(_xlsx([["k"], ["v"]])))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for n in src.namelist():
                z.writestr(n, bomb if n == "xl/worksheets/sheet1.xml" else src.read(n))
        try:
            p = parse_upload(buf.getvalue())
        except ImxError:
            continue
        flat = str(p.rows) + str(p.header)
        assert "root:" not in flat and "aaaaaaaaaaaaaaaaaaaa" not in flat


def test_csv_field_size_limit_not_mutated():
    import csv

    before = csv.field_size_limit()
    parse_upload(b"k\nv\n", filename="a.csv", limits=ReaderLimits(max_field_chars=5))
    assert csv.field_size_limit() == before


def test_parse_number_rejects_underscore_separator() -> None:
    from app.framework.imx.validate import _parse_number

    assert _parse_number("1_0") is None
    assert _parse_number("10") == Decimal("10")


def test_csv_never_starts_a_formula_cell_in_either_separator():
    """Semua string pendek dari alfabet berbahaya, dibaca ulang dengan `,` maupun `;`."""
    spec = SheetSpec("x", tuple(ColumnSpec(k, k.upper()) for k in "abc"))
    for n in range(1, 5):
        for chars in itertools.product('=";,\na ', repeat=n):
            row = {"a": "Z", "b": "".join(chars) + "+1", "c": "akhir"}
            text = _csv_text(write_rows_csv(spec, [row], allowed=ALL_COLUMNS))
            for sep in ",;":
                for cells in csv.reader(io.StringIO(text, newline=""), delimiter=sep):
                    bad = [c for c in cells if c.lstrip(" \n")[:1] in ("=", "+")]
                    assert not bad, (row["b"], sep, bad)
