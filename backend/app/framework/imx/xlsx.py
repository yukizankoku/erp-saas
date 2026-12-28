"""Pembaca xlsx minimal untuk berkas dari luar (CORE-IMX-07).

openpyxl membuat objek untuk semua isi paket (gaya, gambar, nama terdefinisi, lembar lain) dan
mengikuti relasi bersarang, jadi berkas puluhan KB bisa memakan 1 GB atau berjalan berjam-jam. Di
sini hanya bagian yang dibutuhkan yang dibuka, masing-masing sekali: relasi, workbook, gaya (untuk
mengenali tanggal), teks bersama, dan satu lembar. Isinya dibaca sebagai aliran, tanpa pohon XML.
"""

import math
import posixpath
import re
import zipfile
from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import Any, Final, Literal, Protocol
from xml.parsers import expat

from openpyxl.utils.datetime import MAC_EPOCH, WINDOWS_EPOCH, from_excel

from app.framework.errors import ImxError

_CHUNK = 1 << 16
_MAX_TOKEN = 1 << 18  # satu tag beserta atributnya, atau satu komentar
_MAX_NAMES = 1_000  # nama elemen & atribut berbeda: expat menyimpan semuanya
_MAX_DEPTH = 50
_CELL_REF = re.compile(r"([A-Z]{1,3})[0-9]{1,7}")
_ESCAPED = re.compile(r"_x([0-9A-Fa-f]{4})_")

# Sel berumus tanpa nilai tersimpan (lazim di berkas buatan pustaka): jangan dianggap kosong.
UNCALCULATED: Final = object()

DateKind = Literal["date", "elapsed"] | None
Attrs = Mapping[str, str]


class _Handler(Protocol):
    def start(self, tag: str, attrs: Attrs) -> None: ...

    def end(self, tag: str) -> None: ...

    def text(self, data: str) -> None: ...


def _invalid() -> ImxError:
    return ImxError("imx.invalid_file")


class _Package:
    """Membuka bagian paket paling banyak sekali, dengan jatah elemen untuk seluruh berkas."""

    def __init__(self, zf: zipfile.ZipFile, max_elements: int) -> None:
        self._zf, self._left = zf, max_elements
        self._opened: set[str] = set()

    def parse[H: _Handler](self, name: str, handler: H) -> H:
        if name in self._opened:  # dua peran menunjuk bagian yang sama
            raise _invalid()
        self._opened.add(name)
        names: set[str] = set()
        depth = 0

        def start(tag: str, attrs: dict[str, str]) -> None:
            nonlocal depth
            depth += 1
            self._left -= 1
            names.add(tag)
            names.update(attrs)
            if self._left < 0 or depth > _MAX_DEPTH or len(names) > _MAX_NAMES:
                raise ImxError("imx.too_complex")
            handler.start(tag.rpartition(":")[2], attrs)

        def end(tag: str) -> None:
            nonlocal depth
            depth -= 1
            handler.end(tag.rpartition(":")[2])

        def doctype(*_: Any) -> None:
            raise _invalid()

        parser = expat.ParserCreate(intern=None)
        parser.buffer_text = True
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = handler.text
        parser.StartDoctypeDeclHandler = doctype
        # expat >= 2.6 menunda tag yang belum utuh; tanpa ini ukurannya tidak bisa dibatasi dini.
        if hasattr(parser, "SetReparseDeferralEnabled"):
            parser.SetReparseDeferralEnabled(False)
        fed = 0
        with self._zf.open(name) as part:
            while chunk := part.read(_CHUNK):
                parser.Parse(chunk, False)
                fed += len(chunk)
                if fed - parser.CurrentByteIndex > _MAX_TOKEN:
                    raise ImxError("imx.too_complex")
        parser.Parse(b"", True)
        return handler


class _Rels:
    """Relasi internal: id → (jenis, bagian yang dituju)."""

    def __init__(self, base: str) -> None:
        self._base = base
        self.items: dict[str, tuple[str, str]] = {}

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "Relationship" and attrs.get("TargetMode") != "External":
            target = posixpath.normpath(posixpath.join("/", self._base, attrs["Target"]))
            kind = attrs["Type"].rpartition("/")[2]
            self.items[attrs["Id"]] = (kind, target.lstrip("/"))

    def end(self, tag: str) -> None: ...

    def text(self, data: str) -> None: ...

    def find(self, kind: str) -> str | None:
        return next((target for k, target in self.items.values() if k == kind), None)


class _Workbook:
    def __init__(self) -> None:
        self.sheets: list[tuple[str, str]] = []  # (nama, id relasi)
        self.date1904 = False

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "sheet" and attrs.get("state", "visible") == "visible":
            relation = next(v for k, v in attrs.items() if k.endswith(":id"))
            self.sheets.append((attrs["name"], relation))
        elif tag == "workbookPr":
            self.date1904 = attrs.get("date1904") in ("1", "true")

    def end(self, tag: str) -> None: ...

    def text(self, data: str) -> None: ...


def date_kind(code: str) -> DateKind:
    """Kode format angka → tanggal/jam, durasi (`[h]:mm`), atau bukan keduanya. Waktu linear."""
    kind: DateKind = None
    i, size = 0, len(code)
    while i < size:
        ch = code[i]
        if ch == ";":  # bagian pertama saja
            break
        if ch in "\\_*":  # karakter berikutnya harfiah
            i += 2
            continue
        if ch in '"[':
            close = code.find('"' if ch == '"' else "]", i + 1)
            if close < 0:
                break
            if ch == "[" and close - i <= 3 and code[i + 1 : close].lower() in _ELAPSED:
                return "elapsed"
            i = close + 1
            continue
        if ch in "dmyhsDMYHS":
            kind = "date"
        i += 1
    return kind


_ELAPSED = frozenset({"h", "hh", "m", "mm", "s", "ss"})
# Format bawaan Excel yang tidak ditulis di berkas.
_BUILTIN: Mapping[int, DateKind] = {
    **dict.fromkeys((*range(14, 23), 45, 47), "date"),
    46: "elapsed",
}


class _Styles:
    """Hanya format angka tiap gaya sel."""

    def __init__(self) -> None:
        self._in_cells = self._in_formats = False
        self._formats: dict[int, DateKind] = dict(_BUILTIN)
        self._cells: list[int] = []

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "cellXfs":
            self._in_cells = True
        elif tag == "xf" and self._in_cells:
            self._cells.append(int(attrs.get("numFmtId", 0)))
        elif tag == "numFmts":
            self._in_formats = True
        elif tag == "numFmt" and self._in_formats:  # `<dxf>` memakai nomor yang sama untuk hal lain
            self._formats[int(attrs["numFmtId"])] = date_kind(attrs["formatCode"])

    def end(self, tag: str) -> None:
        if tag == "cellXfs":
            self._in_cells = False
        elif tag == "numFmts":
            self._in_formats = False

    def text(self, data: str) -> None: ...

    def kinds(self) -> list[DateKind]:
        return [self._formats.get(i) for i in self._cells]


def _unescape(text: str) -> str:
    """`_x000D_` → karakternya (ECMA-376 22.9.2.19), kecuali kontrol dan surrogate."""

    def char(match: re.Match[str]) -> str:
        code = int(match[1], 16)
        if (code < 0x20 and code not in (9, 10, 13)) or 0xD800 <= code <= 0xDFFF:
            return match[0]
        return chr(code)

    return _ESCAPED.sub(char, text) if "_x" in text else text


class _Text:
    """Kumpulkan teks sampai batas; lebih dari itu ditandai, tidak disimpan."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self.reset()

    def reset(self) -> None:
        self._parts: list[str] = []
        self._size = 0

    def add(self, data: str) -> None:
        self._size += len(data)
        if self._size <= self._limit:
            self._parts.append(data)

    def value(self) -> str | None:
        return None if self._size > self._limit else _unescape("".join(self._parts)).strip()


class _Strings:
    """Teks bersama; dipangkas di sini agar sel yang memakainya berbagi satu objek."""

    def __init__(self, max_chars: int) -> None:
        self.items: list[str | None] = []  # None = melebihi batas
        self._text = _Text(max_chars)
        self._inside = self._phonetic = self._capture = False

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "t":
            self._capture = self._inside and not self._phonetic
        elif tag == "si":
            self._inside = True
            self._text.reset()
        elif tag == "rPh":
            self._phonetic = True

    def end(self, tag: str) -> None:
        if tag == "t":
            self._capture = False
        elif tag == "si":
            self._inside = False
            self.items.append(self._text.value())
        elif tag == "rPh":
            self._phonetic = False

    def text(self, data: str) -> None:
        if self._capture:
            self._text.add(data)


def _column(ref: str) -> int:
    match = _CELL_REF.fullmatch(ref)
    if match is None:
        raise _invalid()
    number = 0
    for ch in match[1]:
        number = number * 26 + ord(ch) - 64
    return number


def _number(text: str) -> int | float:
    if len(text) > 400 or "_" in text:
        raise _invalid()
    number = float(text) if any(ch in text for ch in ".eE") else int(text)
    if not math.isfinite(number):
        raise _invalid()
    return number


class _Sheet:
    """Baris berisi nilai: (nomor baris, sel tanpa ekor kosong)."""

    def __init__(
        self,
        strings: list[str | None],
        kinds: list[DateKind],
        *,
        date1904: bool,
        max_rows: int,
        max_columns: int,
        max_chars: int,
    ) -> None:
        self.rows: list[tuple[int, list[Any]]] = []
        self._strings, self._kinds = strings, kinds
        self._epoch = MAC_EPOCH if date1904 else WINDOWS_EPOCH
        self._max_rows, self._max_columns = max_rows, max_columns
        self._text = _Text(max_chars)
        self._in_data = self._in_cell = self._phonetic = self._capture = False
        self._formula = self._has_result = False
        self._row = self._col = 0
        self._cells: list[Any] = []
        self._type, self._style = "n", 0

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "c":
            if not self._in_data:
                return
            ref = attrs.get("r")
            self._col = self._col + 1 if ref is None else _column(ref)
            self._type = attrs.get("t", "n")
            self._style = int(attrs.get("s", 0))
            self._in_cell, self._formula, self._has_result = True, False, False
            self._text.reset()
        elif tag == "f":
            self._formula = True
        elif tag == "v":
            self._has_result = self._type == "str"  # teks kosong pun hasil; `<v/>` angka bukan
            self._capture = self._in_cell and self._type != "inlineStr"
        elif tag == "t":
            self._capture = self._in_cell and self._type == "inlineStr" and not self._phonetic
        elif tag == "row":
            if not self._in_data:
                return
            number = attrs.get("r")
            row = self._row + 1 if number is None else int(number[:8])
            if row <= self._row:
                raise _invalid()
            self._row, self._col, self._cells = row, 0, []
        elif tag == "sheetData":
            self._in_data = True
        elif tag == "rPh":
            self._phonetic = True

    def end(self, tag: str) -> None:
        if tag == "c":
            if self._in_cell:
                self._in_cell = False
                value = self._value()
                if value is None and self._formula and not self._has_result:
                    value = UNCALCULATED
                self._store(value)
        elif tag in ("v", "t"):
            self._capture = False
        elif tag == "row":
            if self._cells:
                self.rows.append((self._row, self._cells))
                self._cells = []
        elif tag == "sheetData":
            self._in_data = False
        elif tag == "rPh":
            self._phonetic = False

    def text(self, data: str) -> None:
        if self._capture:
            self._text.add(data)

    def _store(self, value: Any) -> None:
        if value is None:
            return
        if self._row > self._max_rows + 1:
            raise ImxError("imx.too_many_rows")
        if self._col > self._max_columns:
            if self._row == 1:
                raise _invalid()
            return  # tanpa judul, tidak bisa dipetakan
        gap = self._col - len(self._cells)
        if gap < 1:  # sel ganda atau tidak berurutan
            raise _invalid()
        self._cells += [None] * (gap - 1)
        self._cells.append(value)

    def _value(self) -> Any:
        text = self._text.value()
        if text is None:
            raise ImxError("imx.field_too_large")
        if not text:
            return None
        if self._type == "s":
            index = int(text)
            if index < 0:
                raise _invalid()
            shared = self._strings[index]
            if shared is None:
                raise ImxError("imx.field_too_large")
            return shared or None
        if self._type in ("str", "inlineStr", "e"):
            return text
        if self._type == "b":
            return text in ("1", "true")
        if self._type == "d":
            return datetime.fromisoformat(text)
        number = _number(text)
        kind = self._kinds[self._style] if self._style < len(self._kinds) else None
        if kind is None:
            return number
        try:
            return from_excel(number, self._epoch, timedelta=kind == "elapsed")
        except (OverflowError, ValueError):
            return "#VALUE!"  # di luar rentang tanggal Excel


def _pick_sheet(workbook: _Workbook, rels: _Rels, preferred: str) -> str:
    sheets: Iterator[tuple[str, tuple[str, str]]] = (
        (name, rels.items[rid]) for name, rid in workbook.sheets if rid in rels.items
    )
    found = [(name, target) for name, (kind, target) in sheets if kind == "worksheet"]
    if not found:
        raise _invalid()
    return next((target for name, target in found if name == preferred), found[0][1])


def read_sheet(
    zf: zipfile.ZipFile,
    *,
    preferred: str,
    max_rows: int,
    max_columns: int,
    max_chars: int,
    max_elements: int,
) -> list[tuple[int, list[Any]]]:
    """Baris lembar `preferred`, atau lembar pertama. Rumus tidak dievaluasi: yang dibaca nilai yang
    tersimpan. Bentuk yang tidak dikenal → exception apa pun; pemanggil menjadikannya
    `imx.invalid_file`."""
    package = _Package(zf, max_elements)
    main = package.parse("_rels/.rels", _Rels("")).find("officeDocument")
    if main is None:
        raise _invalid()
    folder, file = posixpath.split(main)
    rels = package.parse(posixpath.join(folder, "_rels", f"{file}.rels"), _Rels(folder))
    workbook = package.parse(main, _Workbook())
    sheet = _pick_sheet(workbook, rels, preferred)
    styles, strings = rels.find("styles"), rels.find("sharedStrings")
    kinds = package.parse(styles, _Styles()).kinds() if styles else []
    shared = package.parse(strings, _Strings(max_chars)).items if strings else []
    return package.parse(
        sheet,
        _Sheet(
            shared,
            kinds,
            date1904=workbook.date1904,
            max_rows=max_rows,
            max_columns=max_columns,
            max_chars=max_chars,
        ),
    ).rows
