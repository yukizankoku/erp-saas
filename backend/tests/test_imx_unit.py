"""Unit import/export generik (CORE-IMX): tanpa DB."""

import csv
import io
import itertools
import re
import time
import zipfile
from datetime import date, datetime, timedelta
from datetime import time as dtime
from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.utils.datetime import CALENDAR_MAC_1904
from openpyxl.worksheet._writer import ALL_TEMP_FILES

from app.framework.errors import _MESSAGES, ImxError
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
from app.framework.imx.xlsx import UNCALCULATED, date_kind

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
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_FAST = ReaderLimits(max_elements=5_000, max_compression_ratio=1e9)


def _with_parts(**parts: str) -> bytes:
    """Workbook wajar dengan beberapa bagian diganti/ditambah (`__` = `/`)."""
    named = {f"xl/{k.replace('__', '/')}.xml": v for k, v in parts.items()}
    if "rels" in parts:
        named["xl/_rels/workbook.xml.rels"] = named.pop("xl/rels.xml")
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(_xlsx([["Kode", "Nama"], ["a", "A"]]))) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z,
    ):
        for name in src.namelist():
            if name not in named:
                z.writestr(name, src.read(name))
        for name, content in named.items():
            z.writestr(name, content)
    return out.getvalue()


def _sheet(body: str, attrs: str = "") -> str:
    return f'<worksheet xmlns="{_MAIN}"{attrs}><sheetData>{body}</sheetData></worksheet>'


def _rels(*items: tuple[str, str]) -> str:
    rows = "".join(
        f'<Relationship Id="r{i}" Type="{_REL}/{kind}" Target="{target}"/>'
        for i, (kind, target) in enumerate(items, start=1)
    )
    return f"<Relationships>{rows}</Relationships>"


def _workbook(*names: str, tag: str = "sheet") -> str:
    refs = "".join(
        f'<{tag} name="{n}" sheetId="{i}" r:id="r{i}"/>' for i, n in enumerate(names, start=1)
    )
    return f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><sheets>{refs}</sheets></workbook>'


_ONE_ROW = '<row r="1"><c r="A1"><v>1</v></c></row>'
_BOTH = _rels(("worksheet", "worksheets/sheet1.xml"), ("sharedStrings", "sharedStrings.xml"))


@pytest.mark.parametrize(
    ("parts", "code"),
    [
        # Elemen kosong berjumlah banyak: gaya, sel, teks bersama, dan elemen tak dikenal.
        ({"styles": "<styleSheet><cellXfs>" + "<xf/>" * 6_000 + "</cellXfs></styleSheet>"}, "c"),
        ({"styles": "<styleSheet><fonts>" + "<c/><v/>" * 3_000 + "</fonts></styleSheet>"}, "c"),
        ({"worksheets__sheet1": _sheet("<row>" + "<c/>" * 6_000 + "</row>")}, "c"),
        (
            {"rels": _BOTH, "workbook": _workbook("a"), "sharedStrings": "<sst>" + "<si/>" * 6_000},
            "c",
        ),
        # Komentar besar di depan tidak menunda penghitungan (expat >= 2.6).
        ({"styles": "<a><!--" + "x" * 200_000 + "-->" + "<xf/>" * 6_000 + "</a>"}, "c"),
        # Atribut: banyak dalam satu tag, satu yang sangat panjang, atau nama yang selalu baru.
        ({"styles": "<a " + " ".join(f'b{i}=""' for i in range(90_000)) + "/>"}, "c"),
        ({"styles": '<a b="' + "x" * 600_000 + '"/>'}, "c"),
        ({"styles": "<a>" + "".join(f'<b c{i}=""/>' for i in range(1_100)) + "</a>"}, "c"),
        ({"styles": "<a>" * 60 + "</a>" * 60}, "c"),
        # Entitas dan satu bagian untuk dua peran.
        ({"worksheets__sheet1": '<!DOCTYPE a [<!ENTITY b "c">]>' + _sheet(_ONE_ROW)}, "i"),
        ({"rels": _BOTH.replace("sharedStrings.xml", "worksheets/sheet1.xml")}, "i"),
        # Rusak atau tidak masuk akal.
        ({"worksheets__sheet1": _sheet(_ONE_ROW)[:-5]}, "i"),
        ({"worksheets__sheet1": _sheet(_ONE_ROW * 2)}, "i"),
        ({"worksheets__sheet1": _sheet('<row><c t="s"><v>-1</v></c></row>')}, "i"),
        ({"worksheets__sheet1": _sheet("<row><c><v>1_0</v></c></row>")}, "i"),
        ({"worksheets__sheet1": _sheet(f"<row><c><v>{'9' * 5_000}</v></c></row>")}, "i"),
        ({"worksheets__sheet1": _sheet('<row><c r="ABCD1"><v>1</v></c></row>')}, "i"),
        ({"workbook": _workbook("a").replace("r1", "zzz")}, "i"),
    ],
)
def test_crafted_xlsx_is_rejected(parts, code):
    started = time.perf_counter()
    with pytest.raises(ImxError) as e:
        parse_upload(_with_parts(**parts), limits=_FAST)
    assert _code(e) == {"c": "imx.too_complex", "i": "imx.invalid_file"}[code]
    assert time.perf_counter() - started < 5


def test_xlsx_parts_that_are_not_needed_are_never_opened():
    """Lembar lain, gambar, nama terdefinisi, dan relasi bersarang tidak ikut dibaca."""
    bomb = "<a>" + "<b/>" * 50_000 + "</a>"
    names = [f"s{i}" for i in range(900)]
    many = _rels(*[("worksheet", "worksheets/sheet1.xml")] * 900, ("theme", "theme/theme1.xml"))
    data = _with_parts(
        workbook=_workbook(*names), rels=many, theme__theme1=bomb, worksheets__sheet2=bomb,
        charts__chart1=bomb, worksheets__sheet1=_sheet(_ONE_ROW),
    )  # fmt: skip
    assert parse_upload(data, limits=_FAST).header == ["1"]


def test_damaged_zip_entry_is_rejected():
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(_xlsx([["Kode"], ["a"]]))) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z,
    ):
        for name in src.namelist():
            z.writestr(name, src.read(name))
    data = bytearray(out.getvalue())
    data[data.index(b"<sheetData>") - 3] ^= 1  # CRC tidak cocok lagi
    with pytest.raises(ImxError) as e:
        parse_upload(bytes(data))
    assert _code(e) == "imx.invalid_file"


def _raises_text_limit(data: bytes) -> None:
    with pytest.raises(ImxError) as e:
        parse_upload(data, limits=ReaderLimits(max_field_chars=10))
    assert _code(e) == "imx.field_too_large"


def test_xlsx_text_limit_applies_to_cells_that_are_used():
    long = "x" * 11
    _raises_text_limit(_xlsx([["Kode"], [long]]))
    sst = f"<sst><si><t>{long}</t></si><si><t>ok</t></si></sst>"
    cell = '<row r="{0}"><c r="A{0}" t="s"><v>{1}</v></c></row>'
    base = {"rels": _BOTH, "workbook": _workbook("a"), "sharedStrings": sst}
    _raises_text_limit(_with_parts(**base, worksheets__sheet1=_sheet(cell.format(1, 0))))
    unused = _with_parts(**base, worksheets__sheet1=_sheet(cell.format(1, 1)))
    assert parse_upload(unused, limits=ReaderLimits(max_field_chars=10)).header == ["ok"]


def test_repeated_text_is_shared_not_copied_per_cell():
    sst = f'<sst><si><t xml:space="preserve">{"x" * 500} </t></si></sst>'
    cells = "".join(f'<row r="{r}"><c r="A{r}" t="s"><v>0</v></c></row>' for r in (1, 2, 3))
    p = parse_upload(
        _with_parts(
            rels=_BOTH, workbook=_workbook("a"), sharedStrings=sst, worksheets__sheet1=_sheet(cells)
        )
    )
    first, second = p.rows[0][1][0], p.rows[1][1][0]
    assert first == "x" * 500 and first is second and cell_to_text(first) is first


def test_xlsx_values_match_openpyxl():
    wb = Workbook()
    ws = wb.active
    rows: list[list[object]] = [
        ["teks", "  spasi  ", "Á & <b>", "0012", None, "baris\nbaru"],
        [1, -2.5, 1e-7, 12345678901234, True, False, 0],
        [datetime(2026, 12, 28), datetime(2026, 12, 28, 9, 30), date(2024, 2, 29), dtime(9, 15)],
        [timedelta(hours=30, minutes=5), None, None, "akhir"],
        [None, None],
        ["#N/A", 3],
    ]
    for row in rows:
        ws.append(row)
    for column, code in enumerate(["dd/mm/yyyy", "[h]:mm", '0 "hari"', "0.00%", "[Red]0;[Blue]0"]):
        cell = ws.cell(row=7, column=column + 1, value=45.5)
        cell.number_format = code
    for epoch in (None, CALENDAR_MAC_1904):
        if epoch is not None:
            wb.epoch = epoch
        out = io.BytesIO()
        wb.save(out)
        expected = load_workbook(out, data_only=True).active
        assert expected is not None
        parsed = parse_upload(out.getvalue())
        got = {1: parsed.header, **dict(parsed.rows)}
        for number, row in enumerate(expected.iter_rows(values_only=True), start=1):
            want = [v.strip() if isinstance(v, str) else v for v in row]
            while want and want[-1] is None:
                want.pop()
            have = got.get(number, [])
            assert [v if v != "" else None for v in have] == want, number


def test_xlsx_from_other_programs():
    """Awalan namespace, relasi absolut dan "strict", sel tanpa alamat, teks kaya, fonetik."""
    x = 'xmlns:x="http://purl.oclc.org/ooxml/spreadsheetml/main"'
    sst = (
        f"<x:sst {x}><x:si><x:r><x:t>Ko</x:t></x:r><x:r><x:t>de</x:t></x:r>"
        "<x:rPh><x:t>abaikan</x:t></x:rPh></x:si>"
        "<x:si><x:t>a_x000D_b_x005F_x0041_ _x0000_</x:t></x:si></x:sst>"
    )
    body = (
        '<x:row><x:c t="s"><x:v>0</x:v></x:c><x:c t="inlineStr"><x:is><x:t>Nama</x:t></x:is></x:c>'
        '</x:row><x:row r="5"><x:c t="s"><x:v>1</x:v></x:c><x:c/><x:c t="str"><x:f>A1</x:f>'
        '<x:v>hasil</x:v></x:c><x:c r="XFD5"><x:v>9</x:v></x:c></x:row>'
    )
    sheet = f"<x:worksheet {x}><x:sheetData>{body}</x:sheetData></x:worksheet>"
    data = _with_parts(
        rels=_rels(("worksheet", "/xl/lembar/satu"), ("sharedStrings", "../xl/sharedStrings.xml")),
        workbook=_workbook("Bebas"),
        sharedStrings=sst,
        worksheets__sheet1=sheet,
    )
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as z:
        for name in src.namelist():
            z.writestr(
                {"xl/worksheets/sheet1.xml": "xl/lembar/satu"}.get(name, name), src.read(name)
            )
    p = parse_upload(out.getvalue())
    assert p.header == ["Kode", "Nama"]
    assert p.rows == [(5, ["a\rb_x0041_ _x0000_", None, "hasil"])]


def test_xlsx_prefers_the_data_sheet():
    wb = Workbook()
    wb.active.append(["Bukan"])
    wb.create_chartsheet("Grafik", 0)
    wb.create_sheet("Data").append(["Kode"])
    out = io.BytesIO()
    wb.save(out)
    assert parse_upload(out.getvalue()).header == ["Kode"]
    wb["Data"].title = "Lain"
    out = io.BytesIO()
    wb.save(out)
    assert parse_upload(out.getvalue()).header == ["Bukan"]


def test_xlsx_columns_beyond_the_limit():
    limits = ReaderLimits(max_columns=2)
    p = parse_upload(_xlsx([["a", "b"], [1, 2, 3]]), limits=limits)
    assert p.rows == [(2, [1, 2])]  # tanpa judul: tidak bisa dipetakan
    with pytest.raises(ImxError) as e:
        parse_upload(_xlsx([["a", "b", "c"]]), limits=limits)
    assert _code(e) == "imx.invalid_file"


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("General", None), ("0.00E+00", None), ("@", None), ('0 "hari"', None), ("0\\d", None),
        ("[Red]0;yyyy", None), ("[$-409]d-mmm", "date"), ("dd/mm/yyyy", "date"),
        ("h:mm AM/PM", "date"),
        ("[h]:mm", "elapsed"), ("[ss]", "elapsed"), ("[" * 200_000, None), ('"' * 199_999, None),
    ],
)  # fmt: skip
def test_date_formats(code, kind):
    started = time.perf_counter()
    assert date_kind(code) == kind
    assert time.perf_counter() - started < 1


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


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("1001.0", "1001"), ("1.23456789012345E14", "123456789012345"), ("1E+3", "1000"),
        ("0.30000000000000004", "0.3"), ("1.1000000000000001", "1.1"), ("1E-7", "0.0000001"),
        ("-0.0", "0"), ("-2.5", "-2.5"), ("12", "12"),
    ],
)  # fmt: skip
def test_xlsx_numbers_read_as_excel_shows_them(raw, text):
    body = _ONE_ROW + f'<row r="2"><c r="A2"><v>{raw}</v></c></row>'
    p = parse_upload(_with_parts(worksheets__sheet1=_sheet(body)))
    assert cell_to_text(p.rows[0][1][0]) == text


def test_xlsx_formats_of_conditional_styles_do_not_change_cells():
    styles = (
        '<styleSheet><numFmts><numFmt numFmtId="164" formatCode="0"/></numFmts><cellXfs>'
        '<xf numFmtId="14"/><xf numFmtId="164"/></cellXfs><dxfs><dxf><numFmt numFmtId="14" '
        'formatCode="0.00%"/><numFmt numFmtId="164" formatCode="dd/mm/yyyy"/></dxf></dxfs>'
        "</styleSheet>"
    )
    body = _ONE_ROW + '<row r="2"><c s="0"><v>46384</v></c><c s="1"><v>1001</v></c></row>'
    p = parse_upload(_with_parts(styles=styles, worksheets__sheet1=_sheet(body)))
    assert p.rows == [(2, [datetime(2026, 12, 28), 1001])]


def test_xlsx_missing_part_is_an_error_not_a_different_value():
    """Tanpa gaya, tanggal akan terbaca sebagai angka."""
    rels = _rels(("worksheet", "worksheets/sheet1.xml"), ("styles", "Styles.xml"))
    with pytest.raises(ImxError) as e:
        parse_upload(_with_parts(rels=rels, workbook=_workbook("a")))
    assert _code(e) == "imx.invalid_file"


def test_xlsx_hidden_sheets_are_skipped():
    wb = Workbook()
    wb.active.append(["Tersembunyi"])
    wb.create_sheet("Terlihat").append(["Kode"])
    wb.worksheets[0].sheet_state = "hidden"
    out = io.BytesIO()
    wb.active = 1
    wb.save(out)
    assert parse_upload(out.getvalue()).header == ["Kode"]


def test_formula_without_a_saved_result_is_reported():
    formula = '<c r="{0}2"><f>1+1</f>{1}</c>'
    body = (
        '<row r="1"><c r="A1" t="str"><v>Kode</v></c><c r="B1" t="str"><v>Nama Produk</v></c>'
        '<c r="C1" t="str"><v>Jumlah</v></c></row><row r="2"><c r="A2" t="str"><v>A</v></c>'
        + formula.format("B", "") + formula.format("C", "<v>2</v>") + "</row>"
    )  # fmt: skip
    p = parse_upload(_with_parts(worksheets__sheet1=_sheet(body)))
    row = validate_rows(SPEC, p, map_headers(SPEC, p.header))[0]
    assert row.errors == [("name", "formula")]
    empty = body.replace('"B2"><f>1+1</f>', '"B2" t="str"><f>1+1</f><v></v>')  # hasil teks kosong
    p = parse_upload(_with_parts(worksheets__sheet1=_sheet(empty)))
    assert validate_rows(SPEC, p, map_headers(SPEC, p.header))[0].errors == [("name", "required")]


def test_template_text_columns_keep_leading_zeros():
    ws = load_workbook(io.BytesIO(build_template(SPEC)))["Data"]
    assert ws.column_dimensions["A"].number_format == "@" and ws["A2"].number_format == "@"
    assert ws.column_dimensions["C"].number_format == "General"


def test_xlsx_formula_not_evaluated():
    wb = Workbook()
    ws = wb.active
    ws.append(["k", "m"])
    ws.append(["=1+1", "x"])
    out = io.BytesIO()
    wb.save(out)
    p = parse_upload(out.getvalue())
    assert p.rows[0][1][0] is UNCALCULATED and cell_to_text(p.rows[0][1][0]) is None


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


@pytest.mark.parametrize(
    "text", ["+62811", "=1", "-5 derajat", "@x", "'t Hart", "'", "''", "O'Neil"]
)
def test_a_value_survives_export_then_import(text):
    from app.framework.imx.escape import escape_formula

    assert cell_to_text(escape_formula(text)) == text


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
@pytest.mark.parametrize(
    "text",
    [
        "Catatan\n- satu\n+ dua\n=3\n@empat",
        "Windows\r\n- satu\r\n\r\n  - menjorok",
        "Cabang;=cmd\t-1",
        'kutip\n"=1\n\'"-2\n"\'+3',
        "aslinya berkutip\n'=1\n''-2\n't Hart",
        "'=1",
        "''+62",
        "=1\n'=2",
    ],
)
def test_multiline_text_survives_export_then_import(text, fmt):
    spec = SheetSpec("Data", (ColumnSpec("a", "-Catatan"), ColumnSpec("b", "B")), import_keys=())
    write = write_rows_csv if fmt == "csv" else write_rows_xlsx
    parsed = parse_upload(write(spec, [{"a": text, "b": text}], allowed=ALL_COLUMNS))
    assert parsed.header == ["-Catatan", "B"]
    ((_, cells),) = parsed.rows
    expected = text if fmt == "csv" else text.replace("\r\n", "\n")  # begitulah XML menyimpannya
    assert [cell_to_text(cell) for cell in cells] == [expected, expected]


@pytest.mark.parametrize("value", ["a\n=1", "a;=1", 'a;"=1', "a;'=1", "a\t\uff1d1", "'=1;=1"])
def test_every_csv_segment_that_starts_a_formula_is_quoted(value):
    from app.framework.imx.escape import safe_csv_cell

    for part in re.split(r"[;\t\r\n]", safe_csv_cell(value)):
        assert not part.lstrip('"').startswith(("=", "\uff1d"))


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
