"""Pemetaan header & validasi per baris (CORE-IMX-04/05). Murni: resolver/lookup dari pemanggil."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from app.framework.imx.reader import ParsedFile, cell_to_text
from app.framework.imx.spec import ALL_COLUMNS, Allowed, ColumnSpec, SheetSpec
from app.framework.imx.xlsx import UNCALCULATED

# Resolver ref: (kolom, nilai teks, nilai kolom sebelumnya di baris itu) → daftar id yang cocok.
# 0 = tidak ditemukan, >1 = ambigu.
RefResolver = Callable[[ColumnSpec, str, Mapping[str, Any]], Sequence[Any]]
# Lookup create-vs-update: nilai kolom kunci → True bila record sudah ada.
ExistsLookup = Callable[[Mapping[str, Any]], bool]

Action = Literal["create", "update"]

_TRUE = {"ya", "y", "true", "1", "yes", "benar"}
_FALSE = {"tidak", "t", "n", "false", "0", "no", "salah"}
_DMY = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")


@dataclass(frozen=True)
class RowResult:
    row_number: int  # nomor baris spreadsheet (header = 1)
    values: dict[str, Any] | None  # None bila ada galat
    # (kunci kolom, kode): `required`, `type`, `choice`, `duplicate`, `not_found`, `ambiguous`,
    # `formula`.
    errors: list[tuple[str, str]] = field(default_factory=list)
    action: Action | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


def norm_header(text: str) -> str:
    t = text.strip().lower()
    if t.endswith("*"):
        t = t[:-1]
    return re.sub(r"[\s_]+", "", t)


@dataclass(frozen=True)
class HeaderMapping:
    index_by_key: dict[str, int]
    unmapped_headers: list[str]
    missing_required: list[str]


def map_headers(
    spec: SheetSpec,
    header: Sequence[str],
    override: Mapping[str, str] | None = None,
    *,
    allowed: Allowed = ALL_COLUMNS,
) -> HeaderMapping:
    """Cocokkan header → kolom. Prioritas: `override` (teks header → kunci kolom), lalu kunci,
    lalu label (tak peka huruf besar/spasi/`_`/tanda `*`). Header tak dikenal (mis. kolom yang
    tidak boleh ditulis oleh FLS) diabaikan dan dilaporkan di `unmapped_headers`.
    `allowed` wajib diisi pemanggil dengan kunci yang boleh ditulis; teruskan juga spec yang sudah
    di-`restrict` ke `validate_rows`."""
    spec = spec.restrict(allowed)  # FLS tulis: kolom terlarang tidak pernah dipetakan
    by_norm: dict[str, str] = {}
    for col in spec.columns:
        by_norm.setdefault(norm_header(col.label), col.key)
    for col in spec.columns:
        by_norm[norm_header(col.key)] = col.key
    over = {norm_header(h): k for h, k in (override or {}).items()}
    valid_keys = {c.key for c in spec.columns}
    index: dict[str, int] = {}
    unmapped: list[str] = []
    for i, h in enumerate(header):
        if not h.strip():
            continue
        key = over.get(norm_header(h)) or by_norm.get(norm_header(h))
        if key is None or key not in valid_keys or key in index:
            unmapped.append(h)
        else:
            index[key] = i
    missing = [c.key for c in spec.columns if c.required and c.key not in index]
    return HeaderMapping(index, unmapped, missing)


_MAX_NUM_CHARS = 64
_MAX_DIGITS = 38
_MAX_EXP = 18


def _parse_number(text: str) -> Decimal | None:
    """Decimal terbatas: panjang teks, digit, dan eksponen dibatasi (anti DoS)."""
    if len(text) > _MAX_NUM_CHARS or "_" in text:
        return None
    try:
        d = Decimal(text.replace(" ", ""))
    except InvalidOperation:
        return None
    if not d.is_finite() or len(d.as_tuple().digits) > _MAX_DIGITS or abs(d.adjusted()) > _MAX_EXP:
        return None
    return d


def _convert(
    col: ColumnSpec, text: str, resolver: RefResolver | None, values: Mapping[str, Any]
) -> tuple[Any, str | None]:
    """(nilai, None) atau (None, kode galat)."""
    t = col.type
    if t == "text":
        return text, None
    if t == "int":
        d = _parse_number(text)
        if d is None or d != d.to_integral_value():
            return None, "type"
        return int(d), None
    if t == "decimal":
        d = _parse_number(text)
        return (None, "type") if d is None else (d, None)
    if t == "date":
        try:
            m = _DMY.match(text)
            if m:
                return date(int(m[3]), int(m[2]), int(m[1])), None
            return date.fromisoformat(text), None
        except ValueError:
            return None, "type"
    if t == "bool":
        low = text.lower()
        if low in _TRUE:
            return True, None
        if low in _FALSE:
            return False, None
        return None, "type"
    if t == "choice":
        for c in col.choices:
            if c.lower() == text.lower():
                return c, None
        return None, "choice"
    # ref
    found = [] if resolver is None else list(resolver(col, text, values))
    if len(found) == 1:
        return found[0], None
    return None, "ambiguous" if found else "not_found"


def validate_rows(
    spec: SheetSpec,
    parsed: ParsedFile,
    mapping: HeaderMapping,
    *,
    resolver: RefResolver | None = None,
    exists: ExistsLookup | None = None,
    defaults: Mapping[str, Any] | None = None,
) -> list[RowResult]:
    """Validasi baris. `exists` WAJIB terscope tenant dan hanya mencakup record yang boleh dibaca
    user; jika tidak, "update vs create" menjadi oracle keberadaan data.

    Sel kosong atau kolom yang tidak dipetakan tidak masuk `values`: record baru memakai `defaults`
    lalu bawaan server, record lama tidak berubah. Kolom `required` hanya wajib untuk record baru;
    kolom kunci selalu wajib."""
    results: list[RowResult] = []
    seen_keys: set[tuple[Any, ...]] = set()
    order = {col.key: i for i, col in enumerate(spec.columns)}
    for row_no, raw in parsed.rows:
        values: dict[str, Any] = {}
        errors: list[tuple[str, str]] = []
        for col in spec.columns:
            idx = mapping.index_by_key.get(col.key)
            cell = raw[idx] if idx is not None and idx < len(raw) else None
            if cell is UNCALCULATED:
                errors.append((col.key, "formula"))
                continue
            text = cell_to_text(cell)
            if text is None:
                if defaults is not None and col.key in defaults:
                    values[col.key] = defaults[col.key]
                continue
            value, code = _convert(col, text, resolver, values)
            if code:
                errors.append((col.key, code))
            else:
                values[col.key] = value
        failed = {key for key, _ in errors}
        action: Action = "create"
        if spec.import_keys and all(k in values for k in spec.import_keys):
            key_tuple = tuple(values[k] for k in spec.import_keys)
            if key_tuple in seen_keys:
                errors.append((spec.import_keys[-1], "duplicate"))
            seen_keys.add(key_tuple)
            if exists is not None and exists({k: values[k] for k in spec.import_keys}):
                action = "update"
        is_new = action == "create" and failed.isdisjoint(spec.import_keys)  # kunci salah: tak tahu
        for col in spec.columns:
            needed = col.key in spec.import_keys or (col.required and is_new)
            if needed and col.key not in values and col.key not in failed:
                errors.append((col.key, "required"))
        if errors:
            errors.sort(key=lambda e: order[e[0]])  # urutan kolom, seperti dibaca di lembar
            results.append(RowResult(row_no, None, errors, None))
        else:
            results.append(RowResult(row_no, values, [], action))
    return results


def collect_errors(results: Sequence[RowResult]) -> list[tuple[int, str, str]]:
    """Daftar (baris, kunci kolom, kode)."""
    return [(r.row_number, key, code) for r in results for key, code in r.errors]
