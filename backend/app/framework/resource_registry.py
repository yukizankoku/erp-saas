"""Registry sumber daya CRUD (ADR 0021 §4): dasar rujukan antar-modul, impor, dan ekspor generik.

Modul pemilik mendaftarkan sumber dayanya; modul lain cukup menyebut kuncinya di `FieldUI(ref=...)`
dan tidak pernah meng-query tabelnya. Kunci yang tidak terdaftar = galat pemrograman (gagal keras).
"""

from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.approval import spec_of
from app.framework.errors import RecordReferenceInvalid
from app.framework.recycle import child_tables, owners_of, record_models
from app.framework.scope import company_of, scope_columns
from app.framework.ui_meta import ModelUI, lines_of

# Nama field per model: {field: (id, en)}; disamakan dengan katalog web oleh test.
FieldLabels = Mapping[str, tuple[str, str]]


@dataclass(frozen=True, slots=True)
class Resource:
    """`service` punya atribut kelas `repository` (turunan `ResourceRepository`) serta metode
    `list/create/update` dengan bentuk `ResourceService`. Model wajib punya kolom `code`; bila
    punya `company_id`, wajib dibatasi scope company dan `company_id`-nya tidak bisa diubah."""

    key: str
    service: type[Any]
    labels: FieldLabels
    examples: Mapping[str, str] = field(default_factory=dict)  # baris contoh template impor

    @property
    def repository(self) -> type[Any]:
        repository: type[Any] = self.service.repository
        return repository

    @property
    def model(self) -> type[Any]:
        model: type[Any] = self.repository.model
        return model

    @property
    def ui(self) -> ModelUI:
        ui: ModelUI = self.model.__ui__
        return ui


class ResourceRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, Resource] = {}

    def register(self, resource: Resource) -> None:
        if resource.ui.key != resource.key:
            raise ValueError(f"{resource.model.__name__}.__ui__.key must equal {resource.key!r}")
        # Dimensi yang tidak dipetakan tidak membatasi apa pun: baris di luar scope ikut terbaca.
        scoped = scope_columns(resource.model)
        for dimension in ("company", "branch", "warehouse"):
            column = f"{dimension}_id"
            if hasattr(resource.model, column) and scoped.get(dimension) != column:
                raise ValueError(
                    f"{resource.key!r}: __scope_columns__ must map {dimension} to {column}"
                )
        if "company" not in scoped and scoped:
            raise ValueError(f"{resource.key!r}: a scoped record needs a company")
        schemas = (resource.ui.create_schema, resource.ui.update_schema)
        written = {name for schema in schemas if schema for name in schema.model_fields}
        if missing := written & tenant_fk_columns(resource.model) - set(
            references_of(resource.model)
        ):
            raise ValueError(f"{resource.key!r}: {sorted(missing)} need FieldUI(ref=...)")
        if (lines := lines_of(resource.model)) is not None:
            line = record_models()[lines.table]
            unchecked = set(lines.input_schema.model_fields) & tenant_fk_columns(line)
            if unchecked := unchecked - set(line_references(resource.model)):
                raise ValueError(
                    f"{resource.key!r}: line {sorted(unchecked)} need FieldUI(ref=...)"
                )
        _check_computed(resource, schemas)
        if resource.ui.update_schema and "company_id" in resource.ui.update_schema.model_fields:
            raise ValueError(f"{resource.key!r}: company_id must not be updatable")
        if is_numbered(resource.model):  # seri penomoran berlaku per company
            if "company" not in scoped:
                raise ValueError(f"{resource.key!r}: a numbered record needs a company")
            code = resource.ui.create_schema.model_fields.get("code")
            if code is None or code.is_required():
                raise ValueError(f"{resource.key!r}: `code` must be optional in the create schema")
        if (spec := spec_of(resource.model)) is not None:
            if spec.document_type != resource.key or "company" not in scoped:
                raise ValueError(f"{resource.key!r}: approval needs its own key and a company")
            if spec.status_column in written:
                raise ValueError(f"{resource.key!r}: only the approval engine sets the status")
        if resource.key in self._entries:
            raise ValueError(f"resource {resource.key!r} is already registered")
        self._entries[resource.key] = resource

    def require(self, key: str) -> Resource:
        try:
            return self._entries[key]
        except KeyError:
            raise LookupError(f"resource {key!r} is not registered") from None

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries)

    def check(self) -> None:
        """Dipanggil sekali setelah semua modul terdaftar (startup): gagal keras bila sebuah rujukan
        menunjuk data yang dibatasi per cabang/gudang, sedangkan record perujuknya tidak. Pengguna
        satu cabang akan membaca nama dan mengubah record milik cabang lain."""
        for key, resource in self._entries.items():
            own = scope_columns(resource.model)
            columns = [
                *references_of(resource.model).items(),
                *((f"lines.{c}", t) for c, t in line_references(resource.model).items()),
            ]
            for column, target in columns:
                finer = {"branch", "warehouse"} & set(scope_columns(self.require(target).model))
                if finer and column not in own.values() and not finer & set(own):
                    raise ValueError(
                        f"{key}.{column}: {target!r} is limited by {sorted(finer)}, "
                        f"so {key!r} needs a column in __scope_columns__ for it"
                    )
            self._check_inherits(key, resource)

    def _check_inherits(self, key: str, resource: Resource) -> None:
        """`__inherits__`: kolom warisan hanya ditulis sistem, induknya tetap, dan induk membawa
        rinciannya saat dihapus. Tanpa ini cabang rincian bisa berbeda dari cabang induknya."""
        inherits = getattr(resource.model, "__inherits__", None)
        if inherits is None:
            return
        link, columns = inherits
        parent = self.require(references_of(resource.model)[link]).model
        if resource.model.__tablename__ not in getattr(parent, "__detail_children__", ()):
            raise ValueError(f"{key}: {parent.__name__}.__detail_children__ must list it")
        create, update = resource.ui.create_schema, resource.ui.update_schema
        written = {n for s in (create, update) if s for n in s.model_fields}
        if set(columns) & written or (update and link in update.model_fields):
            raise ValueError(f"{key}: inherited columns and {link!r} cannot be written by clients")
        if set(columns) != set(scope_columns(parent).values()) - {"company_id"}:
            raise ValueError(f"{key}: inherit every branch and warehouse column of its parent")


def _check_computed(resource: Resource, schemas: tuple[Any, ...]) -> None:
    """Kolom `computed` hanya terisi lewat `prepare_lines`; tanpa itu nilainya diam-diam tetap 0
    (termasuk nominal persetujuan), jadi ditolak saat startup (ADR 0024)."""
    from app.framework.resource import ResourceService  # lokal: impor melingkar

    computed: tuple[str, ...] = getattr(resource.ui, "computed", ())
    lines = lines_of(resource.model)
    line_computed = lines.computed if lines else ()
    if computed and lines is None:
        raise ValueError(f"{resource.key!r}: `computed` needs `lines`")
    if not (computed or line_computed):
        return
    if resource.service.prepare_lines is ResourceService.prepare_lines:
        raise ValueError(f"{resource.key!r}: computed columns need a `prepare_lines` override")
    targets = [(resource.model, computed, schemas)]
    if lines is not None:
        targets.append((record_models()[lines.table], line_computed, (lines.input_schema,)))
    for model, names, inputs in targets:
        if unknown := set(names) - {a.key for a in sa.inspect(model).column_attrs}:
            raise ValueError(f"{resource.key!r}: computed {sorted(unknown)} are not columns")
        if written := {n for s in inputs if s for n in s.model_fields} & set(names):
            raise ValueError(f"{resource.key!r}: computed {sorted(written)} cannot be written")


resources = ResourceRegistry()


def is_numbered(model: type[Any]) -> bool:
    """`__numbered__ = True`: `code` yang dikosongkan diisi dari seri penomoran; jenis dokumennya =
    kunci model (ADR 0021 §7)."""
    return bool(getattr(model, "__numbered__", False))


# Dokumen bernomor tanpa sumber daya terdaftar (tanpa `code`, mis. jurnal).
_numbered_documents: set[str] = set()


def register_numbered_document(key: str) -> None:
    """Tawarkan `key` sebagai `doc_type` seri penomoran. `<key>.view` harus izin terdaftar."""
    _numbered_documents.add(key)


def numbered_keys() -> list[str]:
    numbered = {key for key in resources if is_numbered(resources.require(key).model)}
    return sorted(numbered | _numbered_documents)


def approval_keys() -> list[str]:
    """Sumber daya yang bisa diajukan untuk disetujui (`__approval__`, ADR 0021 §8)."""
    return sorted(key for key in resources if spec_of(resources.require(key).model) is not None)


def references_of(model: type[Any]) -> dict[str, str]:
    """Kolom rujukan model → kunci sumber daya targetnya, seurutan `__ui__.fields`."""
    ui: ModelUI = model.__ui__
    return {column: f.ref for column, f in ui.fields.items() if f.ref is not None}


def line_references(model: type[Any]) -> dict[str, str]:
    """Kolom rujukan baris dokumen (`ModelUI.lines`) → kunci sumber daya targetnya."""
    lines = lines_of(model)
    if lines is None:
        return {}
    return {column: f.ref for column, f in lines.fields.items() if f.ref is not None}


def tenant_fk_columns(model: type[Any]) -> set[str]:
    """Kolom FK komposit ke tabel tenant (selain `tenant_id`/`company_id` pembawa scope)."""
    table = getattr(model, "__table__", None)
    if table is None:
        return set()
    return {
        column
        for constraint in table.foreign_key_constraints
        if "tenant_id" in constraint.column_keys
        for column in constraint.column_keys
        if column != "tenant_id"
    }


async def check_references(
    session: AsyncSession, model: type[Any], values: Mapping[str, Any], company_id: UUID | None
) -> None:
    """Target tiap rujukan di `values` harus terlihat pemanggil dan milik company yang sama.

    Tak ada, terhapus, tenant lain, dan di luar scope sengaja satu galat (422, tanpa oracle).
    Record tanpa company tidak boleh menunjuk target ber-company (termasuk company itu sendiri):
    labelnya akan terbaca oleh pengguna company lain."""
    for column, key in references_of(model).items():
        target_id = values.get(column)
        if target_id is None:
            continue
        target = await resources.require(key).repository(session).referenced(target_id)
        if target is None or company_of(target, company_id) != company_id:
            raise RecordReferenceInvalid()


async def used_by(session: AsyncSession, key: str, record_id: UUID) -> list[str]:
    """Jenis data (nama tabel) aktif yang masih merujuk sebuah record, menurut `FieldUI(ref=...)`
    semua sumber daya terdaftar, termasuk barisnya (dilaporkan sebagai jenis dokumennya).
    Sengaja SELURUH tenant: scope pemanggil atau `X-Company-Id` tidak
    boleh menyembunyikan pemakainya. Anak yang ikut terhapus (`__recycle_children__`) tak dihitung.

    Panggil setelah baris record dikunci `FOR UPDATE` (`ResourceRepository.locked`): penulis rujukan
    memegang `FOR KEY SHARE` (`referenced`), jadi rujukan baru tidak lolos di antaranya."""
    tenant_id = await ensure_tenant_bound(session)
    target = resources.require(key).model
    together = frozenset(child_tables(target))
    checks: list[tuple[str, sa.ColumnElement[bool]]] = []
    for other in resources:
        model = resources.require(other).model
        if model.__tablename__ in together:
            continue
        columns = [column for column, ref in references_of(model).items() if ref == key]
        if columns:
            users = [model.tenant_id == tenant_id, model.deleted_at.is_(None)]
            if model is target:
                users.append(model.id != record_id)
            users.append(sa.or_(*(getattr(model, column) == record_id for column in columns)))
            checks.append((model.__tablename__, sa.exists().where(*users)))
        columns = [column for column, ref in line_references(model).items() if ref == key]
        if not columns:
            continue
        line = record_models()[lines_of(model).table]  # type: ignore[union-attr]
        if line.__tablename__ in together:  # type: ignore[attr-defined]
            continue
        users = [line.tenant_id == tenant_id, line.deleted_at.is_(None)]
        if model is target:  # baris milik record itu sendiri ikut terhapus bersamanya
            parent = next(fk for owner, fk in owners_of(line) if owner is model)
            users.append(getattr(line, parent) != record_id)
        users.append(sa.or_(*(getattr(line, column) == record_id for column in columns)))
        checks.append((model.__tablename__, sa.exists().where(*users)))
    if not checks:
        return []
    found = (await session.execute(sa.select(*(check for _, check in checks)))).one()
    return sorted({name for (name, _), used in zip(checks, found, strict=True) if used})


async def reference_labels(
    session: AsyncSession, key: str, ids: Collection[UUID | None], *, with_code: bool = False
) -> dict[UUID, str]:
    """id target → nama (`with_code`: `kode — nama`, untuk baris dokumen), untuk rujukan milik
    record yang sudah lolos akses (ADR 0019 §3).

    Sengaja tanpa scope/izin target dan termasuk yang terhapus; pemanggil hanya boleh mengirim id
    dari record yang memang boleh dilihat."""
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    tenant_id = await ensure_tenant_bound(session)
    target = resources.require(key)
    model, title = target.model, getattr(target.model, target.ui.title_field)
    columns = [model.id, title]
    if with_code and target.ui.title_field != "code":
        columns.insert(1, model.code)
    rows = await session.execute(
        sa.select(*columns).where(model.tenant_id == tenant_id, model.id.in_(wanted))
    )
    return {row[0]: " — ".join(str(part) for part in row[1:]) for row in rows}
