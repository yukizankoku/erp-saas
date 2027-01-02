#!/usr/bin/env python3
"""Generator modul backend dari spesifikasi YAML (PRD §5.10 butir 6, ADR 0021).

    uv run --project backend python scripts/new_module.py scripts/module_specs/demo.yaml
    uv run --project backend python scripts/new_module.py            # tulis ulang semua modul
    uv run --project backend python scripts/new_module.py --check    # CI: harus sama

Selalu ditulis ulang: `app/modules/<modul>/generated/`, `app/modules/generated.py`, dan
`app/core/plans/generated_modules.py`. Hanya dibuat bila belum ada: `<sumber daya>_service.py`
(aturan bisnis), migrasi, dan kunci i18n.
"""

import argparse
import json
import keyword
import re
import subprocess
import sys
import tempfile
import textwrap
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ROOT = Path(__file__).resolve().parent.parent
HEADER = "# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.\n"
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$", max_length=30)]
Text = Annotated[
    str, StringConstraints(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")
]
FieldType = Literal[
    "text", "long_text", "integer", "quantity", "money", "rate", "date", "bool", "select", "ref"
]
DECIMALS = {"quantity": 6, "money": 4, "rate": 10}  # CLAUDE.md butir 5: tanpa float
MAX_LINES = 500  # = `MAX_LINES` di app/framework/ui_meta.py (dijaga test)
# Semua teks semua baris satu dokumen: body simpan dibatasi 1 MiB (ADR 0024 §2).
MAX_LINE_TEXT = 500_000
# Teks selalu wajib menyatakan `personal`; tipe lain hanya bila namanya lazim untuk data pribadi.
PERSONAL_NAME = re.compile(
    r"(birth|lahir|dob|gender|sex|marital|religion|agama|blood|salary|gaji|wage|income|phone|nik"
    r"|npwp|ktp|passport|identity|tax_id|bank|health|disab)"
)
RESERVED = {
    *("id", "tenant_id", "company_id", "code", "version", "custom_fields", "metadata", "registry"),
    *("created_at", "created_by", "updated_at", "updated_by", "deleted_at", "deleted_by"),
    *("delete_batch_id", "is_posted", "nullable", "approval_status", "approval_context"),
    "approval_editors",
    "lines",
}
# Rujukan yang juga dimensi scope: pengguna ber-scope cabang/gudang hanya melihat miliknya.
SCOPE_REFS = {"org.branch": "branch", "org.warehouse": "warehouse"}
SYSTEM_LABELS = {
    "company_id": ("Perusahaan", "Company"),
    "code": ("Kode", "Code"),
    "approval_status": ("Status persetujuan", "Approval status"),
    "created_at": ("Dibuat", "Created"),
    "updated_at": ("Diubah", "Updated"),
}


# Sama dengan `ACTIONS` di app/core/iam/registry.py (dijaga test).
Action = Literal[
    "view", "create", "edit", "delete", "restore", "purge",
    "approve", "import", "export", "print", "configure",
]  # fmt: skip


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Label(_Strict):
    id: Text
    en: Text


class FieldSpec(_Strict):
    name: Name
    type: FieldType
    label: Label
    required: bool = False
    max: int = Field(default=200, ge=1, le=5000)
    options: dict[Name, Label] = Field(default_factory=dict)
    ref: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
    # Contoh di template impor. Barisnya harus lolos aturan modul; "" = kolomnya kosong.
    example: str | None = Field(default=None, max_length=100, pattern=r"^[^\x00-\x1f]*$")
    unique: bool = False  # tidak boleh kembar di antara data aktif (per company atau tenant)
    min: int | None = Field(default=None, ge=-1_000_000_000, le=1_000_000_000)  # boleh sama
    above: int | None = Field(default=None, ge=-1_000_000_000, le=1_000_000_000)  # harus lebih
    personal: bool | None = None  # True = nilainya tidak ditulis ke log audit (ADR 0010 §6)
    computed: bool = False  # diisi kait server: tidak ada di schema tulis (ADR 0024 §1)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.name in RESERVED or keyword.iskeyword(self.name) or self.name.endswith("_label"):
            raise ValueError(f"field name {self.name!r} is reserved")
        if (self.type == "ref") != (self.ref is not None):
            raise ValueError(f"{self.name}: `ref` is needed for type ref, and only there")
        if (self.type == "ref") != self.name.endswith("_id"):
            raise ValueError(f"{self.name}: reference names, and only those, end with _id")
        if (self.type == "select") != bool(self.options):
            raise ValueError(f"{self.name}: `options` is needed for type select, and only there")
        if self.type == "bool" and self.required:
            raise ValueError(f"{self.name}: a bool always has a value; remove `required`")
        text = self.type in ("text", "long_text")
        if self.unique and self.type != "text":
            raise ValueError(f"{self.name}: `unique` is only for type text")
        if self.min is not None or self.above is not None:
            if self.type != "integer" and self.type not in DECIMALS:
                raise ValueError(f"{self.name}: `min` and `above` are only for numbers")
            if self.min is not None and self.above is not None:
                raise ValueError(f"{self.name}: use `min` or `above`, not both")
        if self.computed:
            if self.type != "integer" and self.type not in DECIMALS:
                raise ValueError(f"{self.name}: `computed` is only for numbers")
            # Kolomnya bermula 0: CHECK `min`/`above` atau isian wajib tidak bisa dijanjikan.
            if self.required or self.min is not None or self.above is not None:
                raise ValueError(f"{self.name}: `computed` excludes `required`, `min`, `above`")
            if self.example is not None:
                raise ValueError(f"{self.name}: a `computed` field has no `example`")
        if self.unique and self.personal:
            # 409/422 "sudah dipakai" memberi tahu bahwa nilai pribadi itu ada di data lain.
            raise ValueError(f"{self.name}: a personal field cannot be `unique`")
        if self.personal is None and (text or PERSONAL_NAME.search(self.name)):
            raise ValueError(f"{self.name}: state `personal: true` or `personal: false`")
        return self


class ApprovalOptions(_Strict):
    amount: Name | None = None  # field `money` yang dinilai sebagai nominal oleh syarat alur


class LinesSpec(_Strict):
    """Baris dokumen (ADR 0024): kelas `<SumberDaya>Line`, kunci `lines` di API."""

    label: Label
    min: int = Field(default=0, ge=0, le=MAX_LINES)  # diperiksa saat diajukan
    max: int = Field(default=MAX_LINES, ge=1, le=MAX_LINES)
    totals: tuple[Name, ...] = ()  # kolom yang dijumlahkan di kaki tabel web
    fields: tuple[FieldSpec, ...] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        names = [f.name for f in self.fields]
        if len(set(names)) != len(names):
            raise ValueError("lines: duplicate field names")
        if "position" in names:
            raise ValueError("lines: field name 'position' is reserved")
        if bad := [f.name for f in self.fields if f.type == "long_text" or f.unique]:
            raise ValueError(f"lines: {bad}: no `long_text` or `unique` in lines")
        if all(f.computed for f in self.fields):
            raise ValueError("lines: at least one field must be written by clients")
        if self.min > self.max:
            raise ValueError("lines: `min` is larger than `max`")
        numbers = {f.name for f in self.fields if f.type == "integer" or f.type in DECIMALS}
        if len(set(self.totals)) != len(self.totals) or not set(self.totals) <= numbers:
            raise ValueError("lines: `totals` must be distinct numeric line fields")
        if sum(f.max for f in self.fields if f.type == "text") * self.max > MAX_LINE_TEXT:
            raise ValueError(f"lines: text `max` times `max` lines exceeds {MAX_LINE_TEXT}")
        return self


class ResourceSpec(_Strict):
    name: Name
    plural: Name
    label: Label
    scope: Literal["company", "tenant"] = "company"
    title: Name = "name"
    numbering: bool = False  # `code` kosong = nomor dari seri penomoran `<modul>.<sumber daya>`
    approval: ApprovalOptions | None = None  # `{}` = bisa diajukan, tanpa nominal
    # Data rincian milik sumber daya lain di modul ini (ADR 0021 §3): ikut hapus/pulih, dan
    # mewarisi cabang/gudang induknya.
    parent: Name | None = None
    # Gabungan field yang tidak boleh kembar di antara data aktif (ADR 0021 §3). Galatnya
    # menunjuk field terakhir.
    unique_together: tuple[tuple[Name, ...], ...] = ()
    fields: tuple[FieldSpec, ...] = Field(min_length=1, max_length=60)
    lines: LinesSpec | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        names = [f.name for f in self.fields]
        if len(set(names)) != len(names):
            raise ValueError(f"{self.name}: duplicate field names")
        title = next((f for f in self.fields if f.name == self.title), None)
        if self.title == "code":
            if self.lines is None:
                raise ValueError(f"{self.name}: title `code` is only allowed with `lines`")
        elif title is None or title.type != "text" or not title.required:
            raise ValueError(f"{self.name}: title {self.title!r} must be a required text field")
        if self.lines is not None:
            self._check_lines(self.lines)
        elif any(f.computed for f in self.fields):
            # Satu-satunya kait hitung adalah `prepare_lines`.
            raise ValueError(f"{self.name}: `computed` needs `lines`")
        for group in self.unique_together:
            if len(group) < 2 or len(set(group)) != len(group) or not set(group) <= set(names):
                raise ValueError(f"{self.name}: `unique_together` needs two or more of its fields")
            if any(f.personal for f in self.fields if f.name in group):
                raise ValueError(f"{self.name}: a personal field cannot be in `unique_together`")
            # NULL selalu dianggap berbeda oleh indeks unik, jadi baris kembar akan lolos.
            if not all(f.required for f in self.fields if f.name in group):
                raise ValueError(f"{self.name}: `unique_together` fields must be required")
        if len({frozenset(group) for group in self.unique_together}) != len(self.unique_together):
            raise ValueError(f"{self.name}: duplicate `unique_together` group")
        if keyword.iskeyword(self.name) or self.name == self.plural:
            raise ValueError(f"{self.name}: name must differ from plural and not be a keyword")
        if self.numbering and not self.in_company:
            raise ValueError(f"{self.name}: numbering needs scope company")
        if self.approval is not None:
            if not self.in_company:
                raise ValueError(f"{self.name}: approval needs scope company")
            amount = self.approval.amount
            if amount and amount not in {f.name for f in self.fields if f.type == "money"}:
                raise ValueError(f"{self.name}: approval amount {amount!r} must be a money field")
        scoped = [f.ref for f in self.fields if f.ref in SCOPE_REFS]
        if len(set(scoped)) != len(scoped):
            raise ValueError(f"{self.name}: at most one field may point to each of {scoped}")
        return self

    def _check_lines(self, lines: LinesSpec) -> None:
        # Penjaga isi dokumen hanya mengenali dokumen ber-persetujuan atau yang bisa terposting.
        if self.approval is None:
            raise ValueError(f"{self.name}: `lines` needs `approval`")
        if self.parent is not None:
            raise ValueError(f"{self.name}: `lines` cannot be combined with `parent`")
        if f"{self.name}_id" in {f.name for f in lines.fields}:
            raise ValueError(f"{self.name}: line field {self.name}_id is reserved")
        amount = self.approval.amount
        if amount and not any(f.name == amount and f.computed for f in self.fields):
            raise ValueError(f"{self.name}: with `lines`, approval amount must be `computed`")

    @property
    def cls(self) -> str:
        return "".join(part.capitalize() for part in self.name.split("_"))

    @property
    def in_company(self) -> bool:
        return self.scope == "company"

    @property
    def code_max(self) -> int:
        return 64 if self.numbering else 32  # nomor hasil pola maks. 64 (ADR 0011 §9)


class PageSpec(_Strict):
    """Halaman yang ditulis tangan: generator hanya mendaftarkan menu dan izinnya."""

    name: Name
    route: Name  # alamat web `/<modul>/<route>`
    label: Label
    actions: tuple[Action, ...]
    menu: bool = True  # False = izin saja, mis. API yang halaman webnya belum ada

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if "view" not in self.actions or len(set(self.actions)) != len(self.actions):
            raise ValueError(f"{self.name}: actions must include `view`, each one once")
        return self


class ModuleSpec(_Strict):
    module: Name
    label: Label
    icon: Name
    order: int = Field(default=100, ge=1, le=10_000)
    resources: tuple[ResourceSpec, ...] = Field(min_length=1, max_length=20)
    pages: tuple[PageSpec, ...] = Field(default=(), max_length=20)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        for values in (
            [r.name for r in self.resources] + [p.name for p in self.pages],
            [r.plural for r in self.resources] + [p.route for p in self.pages],
        ):
            if len(set(values)) != len(values):
                raise ValueError("resource and page names, plurals, and routes must be unique")
        if keyword.iskeyword(self.module) or self.module == "generated":
            raise ValueError(f"module name {self.module!r} is reserved")
        for resource in self.resources:
            if len(self.table(resource)) > 40:
                raise ValueError(f"table name {self.table(resource)!r} is longer than 40")
            for group in resource.unique_together:
                if len(_unique_name(self.table(resource), group)) > 63:
                    raise ValueError(f"{resource.name}: `unique_together` index name is too long")
            if resource.parent is not None:
                self._check_parent(resource)
            if resource.lines is not None:
                if len(self.line_table(resource)) > 40:
                    raise ValueError(f"table {self.line_table(resource)!r} is longer than 40")
                name, tables = f"{resource.name}_line", {self.table(r) for r in self.resources}
                if name in {r.name for r in self.resources} or self.line_table(resource) in tables:
                    raise ValueError(f"{resource.name}: {name!r} is taken by its lines")
        return self

    def _check_parent(self, r: ResourceSpec) -> None:
        parent = next((p for p in self.resources if p.name == r.parent), None)
        if parent is None or parent is r or parent.parent is not None:
            raise ValueError(f"{r.name}: `parent` must be another resource without a parent")
        if not (r.in_company and parent.in_company):
            raise ValueError(f"{r.name}: `parent` needs scope company on both")
        links = [f for f in r.fields if f.ref == self.key(parent)]
        if len(links) != 1 or not links[0].required:
            raise ValueError(f"{r.name}: one required field must point to {self.key(parent)!r}")
        if any(f.ref in SCOPE_REFS for f in r.fields):
            raise ValueError(f"{r.name}: branch and warehouse come from `parent`, do not add them")
        if r.approval is not None:
            raise ValueError(f"{r.name}: a child of `parent` cannot have its own approval")

    def parent_column(self, r: ResourceSpec) -> str | None:
        """Kolom rujukan ke induk (`parent`)."""
        if r.parent is None:
            return None
        return next(f.name for f in r.fields if f.ref == f"{self.module}.{r.parent}")

    def inherited(self, r: ResourceSpec) -> tuple[FieldSpec, ...]:
        """Field cakupan milik induk: kolomnya ada di anak, tetapi diisi sistem, bukan klien."""
        return tuple(
            f for p in self.resources if p.name == r.parent for f in p.fields if f.ref in SCOPE_REFS
        )

    def children(self, r: ResourceSpec) -> tuple[ResourceSpec, ...]:
        return tuple(c for c in self.resources if c.parent == r.name)

    def table(self, r: ResourceSpec) -> str:
        return r.plural if r.plural == self.module else f"{self.module}_{r.plural}"

    def line_table(self, r: ResourceSpec) -> str:
        return f"{self.module}_{r.name}_lines"

    def tables(self) -> list[str]:
        out = [self.table(r) for r in self.resources]
        return out + [self.line_table(r) for r in self.resources if r.lines]

    def all_fields(self) -> list[FieldSpec]:
        """Field kepala dan baris semua sumber daya."""
        return [
            f for r in self.resources for f in (*r.fields, *(r.lines.fields if r.lines else ()))
        ]

    def key(self, r: ResourceSpec) -> str:
        return f"{self.module}.{r.name}"

    def route(self, r: ResourceSpec) -> str:
        return f"/{self.module}/{r.plural}".replace("_", "-")


class Target(BaseModel):
    """Yang perlu diketahui tentang sumber daya yang dirujuk."""

    table: str
    in_company: bool
    module: str
    limited_by: frozenset[str] = frozenset()  # dimensi scope cabang/gudang milik target


def load(path: Path) -> ModuleSpec:
    return ModuleSpec.model_validate(yaml.safe_load(path.read_text("utf-8")))


# --------------------------------------------------------------------------------- render
def _unique_name(table: str, columns: tuple[str, ...]) -> str:
    return f"uq_{table}_{'_'.join(columns)}"


def _tuple(values: Iterable[str]) -> str:
    return "(" + "".join(f"{v!r}, " for v in values) + ")"


def _literal(values: tuple[str, ...]) -> str:
    """Tuple tanpa koma penutup: ruff menuliskannya satu baris bila muat."""
    return "(" + ", ".join(repr(v) for v in values) + ")"


def _column(f: FieldSpec) -> tuple[str, str]:
    """(anotasi, `mapped_column(...)`) SQLAlchemy."""
    python, sql = {
        "text": ("str", f"String({f.max})"),
        "long_text": ("str", "Text"),
        "integer": ("int", "Integer"),
        "date": ("date", "Date"),
        "bool": ("bool", "Boolean"),
        "select": ("str", "String(30)"),
        "ref": ("UUID", ""),
    }.get(f.type, ("Decimal", f"Numeric(20, {DECIMALS.get(f.type, 0)})"))
    optional = not f.required and f.type != "bool" and not f.computed
    annotation = f"{python} | None" if optional else python
    if f.type == "ref":
        return annotation, f"tenant_fk_column(nullable={optional})"
    default = ', server_default=text("false")' if f.type == "bool" else ""
    if f.computed:
        default = ', server_default=text("0")'
    return annotation, f"mapped_column({sql}{default})"


def _lowest(f: FieldSpec) -> str | None:
    """Batas bawah Pydantic dari `min`/`above`; pasangannya CHECK di tabel."""
    if f.above is not None:
        return f"gt={f.above}"
    return None if f.min is None else f"ge={f.min}"


def _input(f: FieldSpec, *, patch: bool) -> str:
    python = {
        "integer": "int",
        "date": "date",
        "bool": "bool",
        "ref": "UUID",
        "select": f"Literal[{', '.join(repr(o) for o in f.options)}]",
        "text": "str",
        "long_text": "str",
    }.get(f.type, "DecimalIn")
    limits = []
    if f.type in ("text", "long_text"):
        # `unique`: teks kosong akan dianggap kembar; kosongkan dengan null.
        limits = ["min_length=1"] * (f.required or f.unique) + [f"max_length={f.max}"]
    elif f.type == "integer":
        limits = [_lowest(f) or "ge=-2147483648", "le=2147483647"]
    elif f.type in DECIMALS:
        limits = ["max_digits=20", f"decimal_places={DECIMALS[f.type]}"]
        limits = [lowest, *limits] if (lowest := _lowest(f)) else limits
    if f.type == "bool" and not patch:
        return f"    {f.name}: bool = False"
    if f.required and not patch:
        return f"    {f.name}: {python}" + (f" = Field({', '.join(limits)})" if limits else "")
    default = f"Field({', '.join(['default=None', *limits])})" if limits else "None"
    return f"    {f.name}: {python} | None = {default}"


def _read(f: FieldSpec) -> str:
    python = {"integer": "int", "date": "date", "bool": "bool", "ref": "UUID"}.get(
        f.type, "DecimalStr" if f.type in DECIMALS else "str"
    )
    optional = " | None" if not f.required and f.type != "bool" and not f.computed else ""
    label = f"\n    {f.name}_label: str | None = None" if f.type == "ref" else ""
    return f"    {f.name}: {python}{optional}{label}"


def _read_lines(spec: ModuleSpec, r: ResourceSpec) -> list[str]:
    lines = [_read(f) for f in (*r.fields, *spec.inherited(r))]
    return lines + ["    approval_status: str"] * bool(r.approval)


def render_schemas(spec: ModuleSpec) -> str:
    out = [
        HEADER + "from datetime import date\nfrom typing import Literal\nfrom uuid import UUID\n",
        "from pydantic import BaseModel, ConfigDict, Field\n",
        "from app.framework.resource_schemas import (CleanInput, CustomFieldsIn, DecimalIn, "
        "DecimalStr, ListPage, PatchInput, RecordRead)\n",
    ]
    for r in spec.resources:
        limits = f"min_length=1, max_length={r.code_max}"
        code = f"str = Field({limits})"
        if r.numbering:
            code = f"str | None = Field(default=None, {limits})"
        company = "    company_id: UUID\n" if r.in_company else ""
        written = [f for f in r.fields if not f.computed]
        nullable = [f.name for f in written if not f.required and f.type != "bool"]
        link = spec.parent_column(r)  # rincian tidak pindah induk
        editable = [f for f in written if f.name != link]
        create_lines = update_lines = detail = ""
        if r.lines:
            out.append(_line_schemas(r, r.lines))
            many, limit = f"list[{r.cls}LineIn]", f"max_length={r.lines.max}"
            create_lines = f"\n    lines: {many} = Field(default_factory=list, {limit})"
            update_lines = f"\n    lines: {many} | None = Field(default=None, {limit})"
            detail = f"""

class {r.cls}Detail({r.cls}Read):
    lines: list[{r.cls}LineRead] = Field(default_factory=list)
"""
        out.append(f"""
class {r.cls}Create(CleanInput):
{company}    code: {code}
{chr(10).join(_input(f, patch=False) for f in written)}
    custom_fields: CustomFieldsIn = Field(default_factory=dict){create_lines}


class {r.cls}Update(PatchInput):
    nullable = frozenset({_tuple(nullable)})

    code: str | None = Field(default=None, {limits})
{chr(10).join(_input(f, patch=True) for f in editable)}
    custom_fields: CustomFieldsIn | None = None{update_lines}


class {r.cls}Read(RecordRead):
{company}    code: str
{chr(10).join(_read_lines(spec, r))}


class {r.cls}Page(ListPage):
    items: list[{r.cls}Read]
{detail}""")
    return "\n".join(out)


def _line_schemas(r: ResourceSpec, lines: LinesSpec) -> str:
    written = [_input(f, patch=False) for f in lines.fields if not f.computed]
    return f"""
class {r.cls}LineIn(CleanInput):
    id: UUID | None = None
{chr(10).join(written)}


class {r.cls}LineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    position: int
{chr(10).join(_read(f) for f in lines.fields)}
"""


def _field_args(table: str, named: str, prefix: str, fields: Iterable[FieldSpec]) -> list[str]:
    """CHECK dan indeks unik per field."""
    args = []
    for f in fields:
        if f.type == "select":
            allowed = ", ".join(f"'{o}'" for o in f.options)
            parts = textwrap.wrap(f"{f.name} IN ({allowed})", 80)  # pilihan banyak: baris ≤ 100
            check = " ".join(f'"{part}{" " * (part is not parts[-1])}"' for part in parts)
            args.append(f'CheckConstraint({check}, name="{f.name}")')
        if f.min is not None or f.above is not None:
            limit = f">= {f.min}" if f.above is None else f"> {f.above}"
            args.append(f'CheckConstraint("{f.name} {limit}", name="{f.name}")')
        if f.unique:
            args.append(
                f'Index("uq_{table}_{named}_{f.name}", {prefix}, "{f.name}", unique=True, '
                "postgresql_where=NOT_DELETED)"
            )
    return args


def _ref_args(
    table: str, prefix: str, refs: Iterable[FieldSpec], targets: dict[str, Target]
) -> list[str]:
    args = []
    for f in refs:
        target = targets[str(f.ref)]
        if target.in_company:
            columns = ("tenant_id", "company_id", "id")
            args.append(
                f'ForeignKeyConstraint(["tenant_id", "company_id", "{f.name}"], '
                f"{[f'{target.table}.{c}' for c in columns]!r}, "
                f'name="fk_{table}_{f.name}", ondelete="RESTRICT")'
            )
        else:
            args.append(f'tenant_fk("{target.table}", "{f.name}", ondelete="RESTRICT")')
        args.append(f'Index("ix_{table}_{f.name}", {prefix}, "{f.name}")')
    return args


def _field_ui(fields: Iterable[FieldSpec]) -> dict[str, str]:
    fields = tuple(fields)
    ui = {f.name: f'FieldUI(ref="{f.ref}")' for f in fields if f.ref is not None}
    ui |= {f.name: 'FieldUI(widget="textarea")' for f in fields if f.type == "long_text"}
    return ui | {f.name: 'FieldUI(type="money")' for f in fields if f.type == "money"}


def _dict(values: dict[str, str]) -> str:
    return "{" + ", ".join(f"{k!r}: {v}" for k, v in values.items()) + "}"


def _computed(fields: Iterable[FieldSpec], prefix: str = ", ", suffix: str = "") -> str:
    names = _tuple(f.name for f in fields if f.computed)
    return "" if names == "()" else f"{prefix}computed={names}{suffix}"


def _columns(fields: Iterable[FieldSpec]) -> list[str]:
    out = []
    for f in fields:
        annotation, column = _column(f)
        out.append(f"    {f.name}: Mapped[{annotation}] = {column}")
    return out


def _personal(fields: Iterable[FieldSpec]) -> str:
    if not (names := ", ".join(repr(f.name) for f in fields if f.personal)):
        return ""
    return f"\n    __audit_personal__: ClassVar[frozenset[str]] = frozenset({{{names}}})"


def _line_model(spec: ModuleSpec, r: ResourceSpec, targets: dict[str, Target]) -> str:
    assert r.lines is not None
    table, parent, link = spec.line_table(r), spec.table(r), f"{r.name}_id"
    fields = r.lines.fields
    refs = [f for f in fields if f.ref is not None]
    keys = ("tenant_id", "company_id", "id")
    args = [
        f'ForeignKeyConstraint(["tenant_id", "company_id", "{link}"], '
        f"{[f'{parent}.{c}' for c in keys]!r}, "
        f'name="fk_{table}_{link}", ondelete="RESTRICT")',
        # Tidak unik: menukar urutan dua baris akan melanggarnya di tengah flush.
        f'Index("ix_{table}_{link}", "tenant_id", "{link}", "position")',
    ]
    prefix, named = "'tenant_id', 'company_id'", "tenant_id_company_id"
    args += _ref_args(table, prefix, refs, targets)
    args += _field_args(table, named, prefix, fields)
    columns = [
        "    company_id: Mapped[UUID] = tenant_fk_column()",
        f"    {link}: Mapped[UUID] = tenant_fk_column()",
        "    position: Mapped[int] = mapped_column(Integer)",
        *_columns(fields),
    ]
    marks = _personal(fields)
    if refs:  # rujukan, bukan isi dokumen lain (`check_documents`)
        marks += f"\n    __document_links__ = {_tuple(f.name for f in refs)}"
    return f"""
class {r.cls}Line(BaseRecord, Base):
    __tablename__ = "{table}"
    __recyclable__ = True{marks}
    __scope_columns__: ClassVar[dict[str, str]] = {{"company": "company_id"}}
    __table_args__ = ({", ".join(args)},)

{chr(10).join(columns)}
"""


def _model(spec: ModuleSpec, r: ResourceSpec, targets: dict[str, Target]) -> str:
    key, table = spec.key(r), spec.table(r)
    fields = (*r.fields, *spec.inherited(r))
    refs = [f for f in fields if f.ref is not None]
    company = ["company_id"] if r.in_company else []
    prefix = ", ".join(repr(c) for c in ["tenant_id", *company])
    named = "_".join(["tenant_id", *company])
    scope = {"company": "company_id"} if r.in_company else {}
    scope |= {SCOPE_REFS[f.ref]: f.name for f in refs if f.ref in SCOPE_REFS}
    ui = {"company_id": 'FieldUI(ref="org.company")'} if r.in_company else {}
    ui |= _field_ui(fields)
    args = [f'custom_fields_gin("{table}")']
    if r.in_company:
        args.append('tenant_fk("companies", "company_id", ondelete="RESTRICT")')
        args.append('UniqueConstraint("tenant_id", "company_id", "id")')  # target FK satu company
    args.append(
        f'Index("uq_{table}_{named}_code", {prefix}, "code", unique=True, '
        "postgresql_where=NOT_DELETED)"
    )
    args += _ref_args(table, prefix, refs, targets)
    args += _field_args(table, named, prefix, fields)
    for group in r.unique_together:
        args.append(
            f'Index("{_unique_name(table, group)}", {prefix}, '
            f"{', '.join(repr(c) for c in group)}, unique=True, postgresql_where=NOT_DELETED)"
        )
    columns_sql = ["    company_id: Mapped[UUID] = tenant_fk_column()"] if r.in_company else []
    columns_sql.append(f"    code: Mapped[str] = mapped_column(String({r.code_max}))")
    columns_sql += _columns(fields)
    marks = "\n    __numbered__ = True" if r.numbering else ""
    if r.approval is not None:
        args.append(f'Index("ix_{table}_approval_status", {prefix}, "approval_status")')
        columns_sql.append("    approval_status: Mapped[str] = approval_status_column()")
        columns_sql.append("    approval_editors: Mapped[list[UUID]] = approval_editors_column()")
        branch = {"branch_id": scope["branch"]} if "branch" in scope else {}
        context = ({"amount": r.approval.amount} if r.approval.amount else {}) | branch
        marks += (
            f'\n    __approval__ = ApprovalSpec(document_type="{key}", context={context!r}, '
            f'link="{spec.route(r)}?id={{id}}", label_column="code", '
            f"names={(r.label.id, r.label.en)!r})"
        )
    marks += _personal(r.fields)
    declared = ""
    if r.lines:
        marks += f"\n    __recycle_children__ = {_tuple([spec.line_table(r)])}"
        declared = (
            f"\n        lines=LinesUI(table={spec.line_table(r)!r}, "
            f"input_schema=schemas.{r.cls}LineIn, read_schema=schemas.{r.cls}LineRead, "
            f"fields={_dict(_field_ui(r.lines.fields))}, min={r.lines.min}, max={r.lines.max}, "
            f"totals={_tuple(r.lines.totals)}{_computed(r.lines.fields)}),"
        )
        declared += _computed(r.fields, prefix="\n        ", suffix=",")
    if children := spec.children(r):
        tables = _tuple(spec.table(c) for c in children)
        marks += f"\n    __detail_children__ = {tables}"
    if link := spec.parent_column(r):
        inherited = _tuple(f.name for f in spec.inherited(r))
        marks += f"\n    __inherits__ = ({link!r}, {inherited})"
    lookups = tuple(dict.fromkeys(["code", r.title, *(f.name for f in r.fields if f.unique)]))
    # Recycle Bin dibuka lintas jenis data: data pribadi tidak dijadikan kunci pencarian (#445).
    personal_names = {f.name for f in r.fields if f.personal}
    recycle_lookups = tuple(n for n in lookups if n not in personal_names)
    listed = ["code", *[f.name for f in r.fields if f.type != "long_text"][:5]]
    status = ["approval_status"] * bool(r.approval)
    return f"""
class {r.cls}(BaseRecord, Base):
    __tablename__ = "{table}"
    __custom_fields_model__: ClassVar[str] = "{key}"
    __recyclable__ = True{marks}
    __attachment_parent__ = "{key}"
    __recycle_search__ = {recycle_lookups!r}
    __recycle_permissions__: ClassVar[dict[str, str]] = {{
        "view": "{key}.view", "delete": "{key}.delete",
    }}
    __scope_columns__: ClassVar[dict[str, str]] = {scope!r}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="{key}",
        read_schema=schemas.{r.cls}Read,
        create_schema=schemas.{r.cls}Create,
        update_schema=schemas.{r.cls}Update,
        endpoints=Endpoints(base="{spec.route(r)}"),
        title_field="{r.title}",
        list_columns={_tuple(dict.fromkeys(["code", r.title, *listed, *status]))},
        searchable={lookups!r},
        sortable=("code",),
        filterable={_tuple([*company, *(f.name for f in refs), *status])},
        fields={_dict(ui)},{declared}
    )
    __table_args__ = ({", ".join(args)},)

{chr(10).join(columns_sql)}
"""


def render_models(spec: ModuleSpec, targets: dict[str, Target]) -> str:
    used = {str(f.ref) for f in spec.all_fields() if f.ref is not None}
    modules = {targets[key].module for key in used} | {"org"}
    imports = "".join(
        f"from app.modules.{m}{'.generated' if m in GENERATED else ''} import models as _{m}_models"
        "  # noqa: F401\n"
        for m in sorted(modules - {spec.module})
    )
    return (
        HEADER
        + "from datetime import date\nfrom decimal import Decimal\nfrom typing import ClassVar\n"
        "from uuid import UUID\n\nfrom sqlalchemy import (Boolean, CheckConstraint, Date, "
        "ForeignKeyConstraint, Index, Integer, Numeric, String, Text, UniqueConstraint, text)\n"
        "from sqlalchemy.orm import Mapped, mapped_column\n\nfrom app.core.db import Base\n"
        "from app.framework.approval import (ApprovalSpec, approval_editors_column, "
        "approval_status_column)\n"
        "from app.framework.record import (NOT_DELETED, BaseRecord, custom_fields_gin, tenant_fk, "
        "tenant_fk_column)\n"
        "from app.framework.ui_meta import Endpoints, FieldUI, LinesUI, ModelUI\n"
        f"{imports}from app.modules.{spec.module}.generated import schemas\n"
        + "".join(_model(spec, r, targets) for r in spec.resources)
        # Sesudah dokumennya (`_sort_key` = modul.NamaKelas) sudah dijamin nama `<Dokumen>Line`.
        + "".join(_line_model(spec, r, targets) for r in spec.resources if r.lines)
    )


GENERATED: set[str] = set()  # modul hasil generate yang dikenal; diisi `main`


def render_controllers(spec: ModuleSpec) -> str:
    services = "".join(
        f"from app.modules.{spec.module}.{r.name}_service import {r.cls}Service\n"
        for r in spec.resources
    )
    schemas = ", ".join(
        f"{r.cls}{part}"
        for r in spec.resources
        for part in ("Create", "Page", "Read", "Update", *(("Detail",) if r.lines else ()))
    )
    out = [
        f"""{HEADER}from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.iam.markers import allow_when_archived
from app.framework.body_limit import SELF_LIMITED
from app.framework.http_version import IfMatch, set_etag
from app.framework.list_export import EXPORT_RESPONSES, ExportParams, export_params
from app.framework.list_import import (IMPORT_BODY, IMPORT_RESPONSES, TEMPLATE_RESPONSES,
    ImportParams, ImportReport, import_file, import_params, import_template)
from app.framework.list_query import ListParams, list_params_dependency
from app.framework.resource import page_meta, read_records
from app.framework.resource_files import ResourceImport, export_resource
from app.modules.approval.submission import Approvals, commit_and_notify, submit_record
from app.modules.enablement.guard import require_module
from app.modules.iam.access import AccessContext, match_active_company, require_permission
from app.modules.{spec.module}.generated import resources as _resources  # noqa: F401
from app.modules.{spec.module}.generated.schemas import ({schemas})
{services}
router = APIRouter(prefix="/{spec.module.replace("_", "-")}", tags=["{spec.module}"])

Session = Annotated[AsyncSession, Depends(get_session)]
Params = Annotated[ListParams, Depends(list_params_dependency())]
Export = Annotated[ExportParams, Depends(export_params)]
Import = Annotated[ImportParams, Depends(import_params)]
# Ditulis setelah izin di tiap endpoint: izinlah yang menetapkan tenant (ADR 0012 §4).
Module = Annotated[None, Depends(require_module("{spec.module}"))]


def _perm(code: str) -> object:
    return Depends(require_permission(code))
"""
    ]
    out += [_routes(spec, r) for r in spec.resources]
    return "\n".join(out)


def _routes(spec: ModuleSpec, r: ResourceSpec) -> str:
    key, cls, one, many = spec.key(r), r.cls, r.name, r.plural
    path = "/" + many.replace("_", "-")
    parents = [*(["company_id"] if r.in_company else [])]
    parents += [f.name for f in (*r.fields, *spec.inherited(r)) if f.type == "ref"]
    query = "".join(f"    {p}: UUID | None = None,\n" for p in parents)
    given = "".join(f", {p}={p}" for p in parents)
    match = "    match_active_company(access, body.company_id)\n" if r.in_company else ""
    detail = f"{cls}Detail" if r.lines else f"{cls}Read"  # jawaban satu dokumen memuat barisnya
    imports = "" if r.lines else _import_routes(key, one, many, path)
    return f"""
@router.get("{path}", response_model={cls}Page)
async def list_{many}(
    access: Annotated[AccessContext, _perm("{key}.view")],
    _module: Module,
    session: Session,
    params: Params,
{query}) -> {cls}Page:
    result = await {cls}Service(session).list(
        params, access.permissions, access=access{given}
    )
    items = await read_records({cls}Read, result.items, session, access)
    return {cls}Page(**page_meta(result), items=items)


@router.post("{path}", response_model={detail}, status_code=status.HTTP_201_CREATED)
async def create_{one}(
    body: {cls}Create,
    access: Annotated[AccessContext, _perm("{key}.create")],
    _module: Module,
    session: Session,
    response: Response,
) -> {detail}:
{match}    record = await {cls}Service(session).create(body, access=access)
    (out,) = await read_records({detail}, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


{imports}@router.get("{path}/export", response_class=Response, responses=EXPORT_RESPONSES)
@allow_when_archived
async def export_{many}(
    access: Annotated[AccessContext, _perm("{key}.export")],
    _module: Module,
    session: Session,
    params: Params,
    export: Export,
{query}) -> Response:
    out = await export_resource(session, access, "{key}", params, export{given})
    await session.commit()  # event audit `export`
    return out


@router.get("{path}/{{{one}_id}}", response_model={detail})
async def get_{one}(
    {one}_id: UUID,
    access: Annotated[AccessContext, _perm("{key}.view")],
    _module: Module,
    session: Session,
    response: Response,
) -> {detail}:
    record = await {cls}Service(session).get({one}_id)
    (out,) = await read_records({detail}, [record], session, access)
    set_etag(response, out.version)
    return out


@router.patch("{path}/{{{one}_id}}", response_model={detail})
async def update_{one}(
    {one}_id: UUID,
    body: {cls}Update,
    access: Annotated[AccessContext, _perm("{key}.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    response: Response,
) -> {detail}:
    record = await {cls}Service(session).update(
        {one}_id, body, expected_version=version, access=access
    )
    (out,) = await read_records({detail}, [record], session, access)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.delete("{path}/{{{one}_id}}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_{one}(
    {one}_id: UUID,
    _: Annotated[AccessContext, _perm("{key}.delete")],
    _module: Module,
    version: IfMatch,
    session: Session,
) -> Response:
    await {cls}Service(session).soft_delete({one}_id, expected_version=version)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
{_submit_route(key, detail, cls, one, path) if r.approval is not None else ""}"""


def _import_routes(key: str, one: str, many: str, path: str) -> str:
    return f"""\
@router.get("{path}/import/template", response_class=Response, responses=TEMPLATE_RESPONSES)
async def {one}_import_template(
    access: Annotated[AccessContext, _perm("{key}.import")],
    _module: Module,
    session: Session,
    request: Request,
) -> Response:
    return await import_template(session, access, ResourceImport(session, access, "{key}"), request)


@router.post(
    "{path}/import",
    response_model=ImportReport,
    responses=IMPORT_RESPONSES,
    openapi_extra=IMPORT_BODY,
    max_body_size=SELF_LIMITED,
)
async def import_{many}(
    access: Annotated[AccessContext, _perm("{key}.import")],
    _module: Module,
    session: Session,
    request: Request,
    params: Import,
) -> ImportReport | Response:
    adapter = ResourceImport(session, access, "{key}")
    out = await import_file(session, access, adapter, request, params)
    await session.commit()
    return out


"""


def _submit_route(key: str, detail: str, cls: str, one: str, path: str) -> str:
    return f"""

@router.post("{path}/{{{one}_id}}/submit", response_model={detail})
async def submit_{one}(
    {one}_id: UUID,
    access: Annotated[AccessContext, _perm("{key}.edit")],
    _module: Module,
    version: IfMatch,
    session: Session,
    approvals: Approvals,
    response: Response,
) -> {detail}:
    service = {cls}Service(session)
    outcome = await submit_record(service, approvals, {one}_id, expected_version=version)
    (out,) = await read_records({detail}, [await service.get({one}_id)], session, access)
    await commit_and_notify(approvals, outcome)
    set_etag(response, out.version)
    return out
"""


def labels_of(spec: ModuleSpec, r: ResourceSpec) -> dict[str, tuple[str, str]]:
    names = (["company_id"] if r.in_company else []) + ["code"]
    out = {n: SYSTEM_LABELS[n] for n in names}
    out |= {f.name: (f.label.id, f.label.en) for f in (*r.fields, *spec.inherited(r))}
    status = ["approval_status"] * bool(r.approval)
    return out | {n: SYSTEM_LABELS[n] for n in (*status, "created_at", "updated_at")}


def example_of(f: FieldSpec) -> str | None:
    if f.example is not None:
        return f.example
    if f.type in ("text", "long_text"):
        return f"Contoh {f.label.id}"[: f.max]
    if f.type == "select":
        return next(iter(f.options))
    return {
        "integer": "1",
        "quantity": "1",
        "money": "10000",
        "rate": "1",
        "date": "2026-12-31",
    }.get(f.type)


def render_resources(spec: ModuleSpec) -> str:
    out = [
        HEADER,
        "from app.framework.custom_fields.registry import customizable\n"
        "from app.framework.resource_registry import Resource, resources\n",
    ]
    out += [
        f"from app.modules.{spec.module}.{r.name}_service import {r.cls}Service\n"
        for r in spec.resources
    ]
    for r in spec.resources:
        written = [f for f in r.fields if not f.computed]
        examples = {"code": "CTH"} | {f.name: e for f in written if (e := example_of(f))}
        out.append(
            f"\nresources.register(Resource({spec.key(r)!r}, {r.cls}Service, "
            f"{labels_of(spec, r)!r}, {examples!r}))\n"
            f"customizable.register({spec.key(r)!r}, {r.cls}Service.repository.model, "
            f"{r.cls}Service.repository)\n"
        )
    return "".join(out)


def render_repositories(spec: ModuleSpec) -> str:
    models = ", ".join(r.cls for r in spec.resources)
    return (
        f"{HEADER}from app.framework.resource import ResourceRepository\n"
        f"from app.modules.{spec.module}.generated.models import {models}\n"
        + "".join(
            f"\n\nclass {r.cls}Repository(ResourceRepository[{r.cls}]):\n    model = {r.cls}\n"
            for r in spec.resources
        )
    )


def render_permissions(spec: ModuleSpec) -> str:
    base = ("view", "create", "edit", "delete", "restore")
    # Dokumen berbaris belum punya impor (ADR 0024 §2): izinnya pun tidak dibuat.
    groups = [
        ("_ACTIONS", (*base, "import", "export"), [r.name for r in spec.resources if not r.lines]),
        ("_LINE_ACTIONS", (*base, "export"), [r.name for r in spec.resources if r.lines]),
    ]
    loops = "".join(
        f"""
{constant} = {_literal(actions)}

for _menu in {_tuple(menus)}:
    registry.register_menu(
        "{spec.module}", _menu, actions={constant}, label_key=f"{spec.module}.{{_menu}}"
    )
"""
        for constant, actions, menus in groups
        if menus
    )
    return f"{HEADER}from app.core.iam.registry import registry\n{loops}" + "".join(
        f'registry.register_menu("{spec.module}", "{p.name}", actions={_tuple(p.actions)}, '
        f'label_key="{spec.module}.{p.name}")\n'
        for p in spec.pages
    )


def render_manifest(spec: ModuleSpec) -> str:
    m = spec.module
    items = "".join(
        f'MenuItem(key="{spec.key(r)}", label="menu.{spec.key(r)}", order={n * 10}, '
        f'route="{spec.route(r)}", permission="{spec.key(r)}.view", model="{spec.key(r)}"),'
        for n, r in enumerate(spec.resources, 1)
    ) + "".join(
        f'MenuItem(key="{m}.{p.name}", label="menu.{m}.{p.name}", order={n * 10}, '
        f'route="{f"/{m}/{p.route}".replace("_", "-")}", permission="{m}.{p.name}.view"),'
        for n, p in enumerate(spec.pages, len(spec.resources) + 1)
        if p.menu
    )
    needs = {str(f.ref).split(".")[0] for f in spec.all_fields() if f.ref} | {"org"}
    needs |= {"numbering"} if any(r.numbering for r in spec.resources) else set()
    needs |= {"approval"} if any(r.approval for r in spec.resources) else set()
    return f"""{HEADER}from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="{m}",
    name="module.{m}",
    version="1.0.0",
    icon="{spec.icon}",
    permissions="app.modules.{m}.generated.permissions",
    depends_on={_tuple(sorted(needs - {m}))},
    menu=(MenuItem(key="{m}", label="menu.{m}", order={spec.order}, children=({items})),),
)
"""


def render_service(spec: ModuleSpec, r: ResourceSpec) -> str:
    base = f"app.modules.{spec.module}.generated"
    computed = [f.name for f in r.fields if f.computed]
    computed += [f"lines.{f.name}" for f in (r.lines.fields if r.lines else ()) if f.computed]
    typing, hook = "", ""
    if computed:
        typing = "from typing import Any\n\n"
        todo = f"{spec.key(r)}: isi {', '.join(computed)}"
        hook = f"""
    async def prepare_lines(
        self, values: dict[str, Any], lines: list[dict[str, Any]], record: {r.cls} | None
    ) -> None:
        # WAJIB diisi: setiap kolom `computed`, di kepala (`values`) dan di setiap baris.
        raise NotImplementedError({todo!r})
"""
    return f'''"""Aturan bisnis {spec.key(r)}. Berkas ini milik Anda: generator tidak menimpanya."""

{typing}from {base}.models import {r.cls}
from {base}.repositories import {r.cls}Repository
from {base}.schemas import {r.cls}Create, {r.cls}Update
from app.framework.resource import ResourceService


class {r.cls}Service(ResourceService[{r.cls}, {r.cls}Create, {r.cls}Update]):
    """Kait: `validate(values, record)` sebelum simpan dan `before_delete(record)`."""

    repository = {r.cls}Repository
{hook}'''


def render_index(specs: list[ModuleSpec]) -> str:
    """Satu berkas untuk `registry.py`, `main.py`, dan Alembic; router dimuat malas agar manifest
    (diimpor lebih dulu oleh registry permission) tidak ikut memuat controller."""
    names = sorted(s.module for s in specs)
    manifests = "".join(
        f"from app.modules.{n}.generated.manifest import manifest as _{n}\n" for n in names
    )
    return f"""{HEADER}from importlib import import_module

from fastapi import APIRouter

from app.core.modules.manifest import ModuleManifest
{manifests}
GENERATED_MODULES: tuple[str, ...] = {_tuple(names)}
GENERATED_MANIFESTS: tuple[ModuleManifest, ...] = ({"".join(f"_{n}, " for n in names)})


def load_models() -> None:
    for name in GENERATED_MODULES:
        import_module(f"app.modules.{{name}}.generated.models")


def generated_routers() -> list[APIRouter]:
    return [
        import_module(f"app.modules.{{name}}.generated.controllers").router
        for name in GENERATED_MODULES
    ]
"""


def render_plan_modules(specs: list[ModuleSpec]) -> str:
    """Dipisah dari `app/modules/generated.py`: katalog paket (core) tidak mengimpor modul."""
    names = _tuple(sorted(s.module for s in specs))
    return f"{HEADER}GENERATED_MODULES: frozenset[str] = frozenset({names})\n"


def i18n_keys(spec: ModuleSpec) -> dict[str, tuple[str, str]]:
    m = spec.module
    out = {f"{prefix}.{m}": (spec.label.id, spec.label.en) for prefix in ("module", "menu")}
    for r in spec.resources:
        key, pair = spec.key(r), (r.label.id, r.label.en)
        out[f"audit.entity.{spec.table(r)}"] = pair  # Log Audit dan Recycle Bin memakai nama tabel
        out |= {f"menu.{key}": pair, key: pair, f"model.{key}": pair, f"model.{key}.plural": pair}
        out |= {f"field.{key}.{n}": label for n, label in labels_of(spec, r).items()}
        for f in r.fields:
            out |= {f"enum.{key}.{f.name}.{o}": (v.id, v.en) for o, v in f.options.items()}
        if r.lines:
            pair = (r.lines.label.id, r.lines.label.en)
            out |= {f"audit.entity.{spec.line_table(r)}": pair, f"field.{key}.lines": pair}
            for f in r.lines.fields:
                out[f"field.{key}.lines.{f.name}"] = (f.label.id, f.label.en)
                prefix = f"enum.{key}.lines.{f.name}"
                out |= {f"{prefix}.{o}": (v.id, v.en) for o, v in f.options.items()}
    for p in spec.pages:
        prefixes = ("menu.", "") if p.menu else ("",)
        out |= {f"{prefix}{m}.{p.name}": (p.label.id, p.label.en) for prefix in prefixes}
    return out


# --------------------------------------------------------------------------------- tulis
def generated_files(spec: ModuleSpec, targets: dict[str, Target]) -> dict[str, str]:
    base = f"modules/{spec.module}/generated"
    return {
        f"{base}/__init__.py": "",
        f"{base}/schemas.py": render_schemas(spec),
        f"{base}/models.py": render_models(spec, targets),
        f"{base}/repositories.py": render_repositories(spec),
        f"{base}/permissions.py": render_permissions(spec),
        f"{base}/manifest.py": render_manifest(spec),
        f"{base}/resources.py": render_resources(spec),
        f"{base}/controllers.py": render_controllers(spec),
    }


def format_files(files: dict[str, str], backend: Path) -> dict[str, str]:
    """Rapikan dengan ruff (impor tak terpakai dibuang) supaya hasilnya lulus lint apa adanya."""
    with tempfile.TemporaryDirectory() as tmp:
        for name, content in files.items():
            path = Path(tmp) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, "utf-8")
        ruff = [sys.executable, "-m", "ruff"]
        for step in (["check", "--fix", "--select", "F401,I"], ["format"]):
            command = [*ruff, *step, "-q", "--no-cache", "--config", "pyproject.toml"]
            # Berkas sementara ada di luar backend/: sebutkan paket sendiri untuk urutan impor.
            command += ["--config", 'lint.isort.known-first-party=["app"]', tmp]
            subprocess.run(command, check=True, cwd=backend)  # noqa: S603  # argumen tetap
        return {name: (Path(tmp) / name).read_text("utf-8") for name in files}


def known_targets(backend: Path, specs: list[ModuleSpec]) -> dict[str, Target]:
    """Sumber daya tulisan tangan (dari registry aplikasi) + semua yang ada di spesifikasi."""
    code = (
        "import json\nimport app.modules.org.services\n"
        "from app.framework.resource_registry import resources as r\n"
        "print(json.dumps({k: [r.require(k).model.__tablename__, "
        "hasattr(r.require(k).model, 'company_id'), "
        "sorted({'branch', 'warehouse'} & set(r.require(k).model.__scope_columns__))] for k in r}))"
    )
    out = subprocess.run(  # noqa: S603  # perintah tetap
        [sys.executable, "-c", code], cwd=backend, check=True, capture_output=True, text=True
    ).stdout
    found = {
        key: Target(
            table=table, in_company=scoped, module=key.split(".")[0], limited_by=frozenset(finer)
        )
        for key, (table, scoped, finer) in json.loads(out.splitlines()[-1]).items()
    }
    for spec in specs:
        for r in spec.resources:
            found[spec.key(r)] = Target(
                table=spec.table(r),
                in_company=r.in_company,
                module=spec.module,
                limited_by=limits_of(spec, r),
            )
    return found


def limits_of(spec: ModuleSpec, r: ResourceSpec) -> frozenset[str]:
    fields = (*r.fields, *spec.inherited(r))
    return frozenset(SCOPE_REFS[f.ref] for f in fields if f.ref in SCOPE_REFS)


def check_targets(spec: ModuleSpec, targets: dict[str, Target]) -> None:
    for r in spec.resources:
        for f in r.lines.fields if r.lines else ():
            if f.ref is None:
                continue
            where = f"{spec.key(r)}.lines.{f.name}"
            if f.ref not in targets:
                raise SystemExit(f"{where}: unknown reference target {f.ref!r}")
            # Tanpa pengecualian `SCOPE_REFS`: sama dengan `ResourceRegistry.check()`.
            limits = targets[f.ref].limited_by
            if limits and not limits & limits_of(spec, r):
                raise SystemExit(
                    f"{where}: {f.ref!r} is limited by {sorted(limits)}; "
                    "the document needs a field that points to the same branch or warehouse"
                )
        for f in r.fields:
            if f.ref is None:
                continue
            if f.ref not in targets:
                raise SystemExit(f"{spec.key(r)}.{f.name}: unknown reference target {f.ref!r}")
            if targets[f.ref].in_company and not r.in_company:
                raise SystemExit(
                    f"{spec.key(r)}.{f.name}: a tenant-wide record cannot point to {f.ref!r}, "
                    "which belongs to one company"
                )
            limits = targets[f.ref].limited_by
            if limits and f.ref not in SCOPE_REFS and not limits & limits_of(spec, r):
                raise SystemExit(
                    f"{spec.key(r)}.{f.name}: {f.ref!r} is limited by {sorted(limits)}; "
                    "add a field that points to the same branch or warehouse"
                )


def add_i18n(locales: Path, keys: dict[str, tuple[str, str]]) -> int:
    added = 0
    for index, lang in enumerate(("id", "en")):
        path = locales / f"{lang}.json"
        catalog: dict[str, Any] = json.loads(path.read_text("utf-8"))
        missing = {k: v[index] for k, v in keys.items() if k not in catalog}
        if missing:
            text = json.dumps(catalog | missing, ensure_ascii=False, indent=2) + "\n"
            path.write_text(text, "utf-8")
        added += len(missing)
    return added


def write_migration(backend: Path, spec: ModuleSpec) -> Path | None:
    versions = backend / "migrations/versions"
    if any(f"_module_{spec.module}.py" in p.name for p in versions.glob("*.py")):
        return None
    ids = [m[1] for p in versions.glob("*.py") if (m := re.match(r"\d{8}_(\d{4})_", p.name))]
    downs = {
        m[1]
        for p in versions.glob("*.py")
        if (m := re.search(r'^down_revision.*"(\w+)"', p.read_text("utf-8"), re.M))
    }
    heads = sorted(set(ids) - downs)
    if len(heads) != 1:
        raise SystemExit(f"expected one migration head, found {heads}")
    now = datetime.now(UTC)
    revision = f"{int(max(ids)) + 1:04d}"
    path = versions / f"{now:%Y%m%d}_{revision}_module_{spec.module}.py"
    args = [spec.module, revision, heads[0], ",".join(spec.tables())]
    script = Path(__file__).with_name("module_migration.py")
    subprocess.run(  # noqa: S603  # argumen dari spesifikasi yang sudah divalidasi
        [sys.executable, str(script), str(path), *args], cwd=backend, check=True
    )
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument(
        "spec", nargs="?", type=Path, help="spesifikasi modul baru atau yang diubah"
    )
    parser.add_argument("--check", action="store_true", help="gagal bila hasil generate berbeda")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    backend: Path = options.root / "backend"
    app = backend / "app"
    modules = app / "modules"
    specs = {s.module: s for s in (load(p) for p in sorted(modules.glob("*/module.yaml")))}
    new: ModuleSpec | None = None
    if options.spec is not None:
        if options.check:
            parser.error("--check takes no specification")
        new = load(options.spec)
        if new.module not in specs and (modules / new.module).exists():
            parser.error(f"module {new.module!r} already exists and was not generated")
        specs[new.module] = new
    GENERATED.clear()
    GENERATED.update(specs)
    ordered = [specs[name] for name in sorted(specs)]
    targets = known_targets(backend, ordered)
    files = {
        "modules/generated.py": render_index(ordered),
        "core/plans/generated_modules.py": render_plan_modules(ordered),
    }
    for spec in ordered:
        check_targets(spec, targets)
        files |= generated_files(spec, targets)
    files = format_files(files, backend)
    if options.check:
        stale = [n for n, c in files.items() if _content(app / n) != c]
        expected = {app / n for n in files}
        stale += [
            str(p.relative_to(app))
            for p in sorted(modules.glob("*/generated/*.py"))
            if p not in expected
        ]
        for name in stale:
            print(f"differs from module.yaml: {name}", file=sys.stderr)
        return 1 if stale else 0
    if new is not None:
        (modules / new.module).mkdir(exist_ok=True)
        (modules / new.module / "__init__.py").touch()
        if options.spec.resolve() != (modules / new.module / "module.yaml").resolve():
            (modules / new.module / "module.yaml").write_text(
                options.spec.read_text("utf-8"), "utf-8"
            )
        once = {
            f"modules/{new.module}/{r.name}_service.py": render_service(new, r)
            for r in new.resources
        }
        once = {n: c for n, c in once.items() if not (app / n).exists()}
        files |= format_files(once, backend) if once else {}
    for name, content in files.items():
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_text(content, "utf-8")
    if new is not None:
        added = add_i18n(options.root / "packages/i18n/src/locales", i18n_keys(new))
        migration = write_migration(backend, new)
        print(
            f"{new.module}: {len(files)} files, {added} i18n keys, "
            f"migration: {migration or 'exists'}"
        )
    return 0


def _content(path: Path) -> str | None:
    return path.read_text("utf-8") if path.exists() else None


if __name__ == "__main__":
    raise SystemExit(main())
