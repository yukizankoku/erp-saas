"""Metadata kolom & sheet untuk import/export (CORE-IMX-01)."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal

ColumnType = Literal["text", "int", "decimal", "date", "bool", "choice", "ref"]
COLUMN_TYPES: tuple[str, ...] = ("text", "int", "decimal", "date", "bool", "choice", "ref")


class _AllColumns:
    """Sentinel: tanpa pembatasan kolom (hanya bila pemanggil memang berhak atas semua kolom)."""

    def __repr__(self) -> str:
        return "ALL_COLUMNS"


ALL_COLUMNS = _AllColumns()
Allowed = Collection[str] | _AllColumns


@dataclass(frozen=True)
class ColumnSpec:
    key: str
    label: str
    type: ColumnType = "text"
    required: bool = False
    choices: tuple[str, ...] = ()
    # `ref`: dicari lewat kode atau nama (resolver milik pemanggil).
    ref_by: Literal["code", "name"] = "code"
    example: str | None = None
    help: str | None = None

    def __post_init__(self) -> None:
        if self.type not in COLUMN_TYPES:
            raise ValueError(f"unknown column type: {self.type}")
        if self.type == "choice" and not self.choices:
            raise ValueError(f"choice column {self.key!r} needs choices")
        for choice in self.choices:
            if not choice or any(ch in choice for ch in '",\r\n') or choice[0] in "=+-@|\t":
                raise ValueError(f"invalid choice value {choice!r} in {self.key!r}")


@dataclass(frozen=True)
class SheetSpec:
    entity: str
    columns: tuple[ColumnSpec, ...]
    # Kunci kolom pencocok create-vs-update (kosong = selalu create).
    import_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        keys = [c.key for c in self.columns]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate column keys")
        missing = set(self.import_keys) - set(keys)
        if missing:
            raise ValueError(f"import_keys not in columns: {sorted(missing)}")

    def column(self, key: str) -> ColumnSpec | None:
        return next((c for c in self.columns if c.key == key), None)

    def restrict(self, allowed: Allowed) -> "SheetSpec":
        """Sisakan kolom yang diizinkan (field-level security). Gagal tertutup: kunci yang tidak
        ada di `allowed` dibuang; `allowed` kosong → tanpa kolom. Urutan spec dipertahankan."""
        if isinstance(allowed, _AllColumns):
            return self
        allowed_set = set(allowed)
        cols = tuple(c for c in self.columns if c.key in allowed_set)
        keys = tuple(k for k in self.import_keys if k in allowed_set)
        # Tanpa seluruh kolom kunci, pencocokan update tidak mungkin → hanya create.
        if len(keys) != len(self.import_keys):
            keys = ()
        return SheetSpec(self.entity, cols, keys)


def filter_columns(
    columns: tuple[ColumnSpec, ...], allowed: Collection[str]
) -> tuple[ColumnSpec, ...]:
    allowed_set = set(allowed)
    return tuple(c for c in columns if c.key in allowed_set)
