"""Repository dan service bersama untuk sumber daya CRUD (ADR 0021).

Modul biasa cukup menurunkan dua kelas ini; aturan bisnisnya ditulis di `validate` (sebelum simpan)
dan `before_delete`. Urutan pemeriksaan tetap: ada/terlihat (404) → scope tulis (403) → versi (409)
→ field kustom → aturan modul → simpan. Service tidak commit: transaksi milik pemanggil, dan setelah
galat sesi wajib di-rollback oleh pemanggil.
"""

from collections.abc import Awaitable, Collection, Mapping, Sequence
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import get_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.approval import reopen_on_change
from app.framework.custom_fields.errors import NotFilterable
from app.framework.custom_fields.service import CustomFieldService
from app.framework.custom_fields.visibility import FieldAudience
from app.framework.document_lines import (
    DocumentLines,
    LineSet,
    out_of_range,
    quantized,
)
from app.framework.documents import document_owners, lock_documents_of
from app.framework.errors import (
    CodeConflict,
    LineIssue,
    RecordFieldInvalid,
    RecordInUse,
    RecordLinesInvalid,
    RecordNotFound,
    RecordReferenceInvalid,
    VersionConflict,
)
from app.framework.list_query import (
    DEFAULT_LIST_PARAMS,
    ListParams,
    ListResult,
    apply_list_query,
    split_custom_filters,
)
from app.framework.plan_quota import prepare_quota_lock
from app.framework.record import BaseRecord
from app.framework.recycle import recycle_children, violation
from app.framework.repository import UNIQUE_VIOLATION, TenantRepository
from app.framework.resource_registry import (
    check_references,
    is_numbered,
    reference_labels,
    references_of,
    resources,
    used_by,
)
from app.framework.resource_schemas import RecordRead
from app.framework.scope import company_of, scope_columns
from app.framework.ui_meta import lines_of


async def saved[T](write: Awaitable[T], model: type[BaseRecord] | None = None) -> T:
    """Jalankan penulisan. Kode yang sudah dipakai record aktif lain → 409 `CodeConflict`; nilai
    field lain yang wajib unik di `model` → 422 yang menunjuk field itu."""
    try:
        return await write
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) != UNIQUE_VIOLATION:
            raise
        field = _unique_field(model, violation(exc, "constraint_name"))
        if field is not None and field != "code":
            raise RecordFieldInvalid(field, "record.value_taken") from exc
        raise CodeConflict() from exc


def _unique_field(model: type[BaseRecord] | None, constraint: str | None) -> str | None:
    """Kolom yang dijaga indeks unik `constraint`: kolom terakhir, setelah tenant dan company."""
    indexes: Any = getattr(getattr(model, "__table__", None), "indexes", ())
    for index in indexes:
        if index.unique and index.name == constraint:
            return str(list(index.columns.keys())[-1])
    return None


async def custom_values(
    session: AsyncSession,
    model_key: str,
    company_id: UUID | None,
    incoming: Mapping[str, Any] | None,
    existing: Mapping[str, Any] | None,
    access: FieldAudience | None,
    record_id: UUID | None,
) -> dict[str, Any]:
    """Nilai `custom_fields` untuk create/update (ADR 0014 §5, §8).

    `access` None = penulisan sistem tanpa field kustom (tidak boleh membawa `custom_fields`);
    dengan `access`, nilai divalidasi untuk actor itu (visibilitas/keterubahan/required).
    """
    if access is None:
        if incoming:
            raise ValueError("custom_fields requires the caller's access context")
        return {}
    validated = await CustomFieldService(session).prepare_write(
        model_key, company_id, incoming or {}, existing, access, record_id=record_id
    )
    return {"custom_fields": validated}


async def custom_changes(
    session: AsyncSession,
    record: BaseRecord,
    incoming: Mapping[str, Any] | None,
    access: FieldAudience | None,
    expected_version: int,
) -> dict[str, Any]:
    """`custom_values` untuk update; pemanggil sudah memeriksa scope tulis. Hasilnya memuat nilai
    lama yang digabung, jadi nilai itu wajib dibaca pada versi `expected_version` (selain itu 409,
    sebelum validasi)."""
    if record.version != expected_version:
        raise VersionConflict()
    return await custom_values(
        session,
        model_key_of(type(record)),
        _company_of(record),
        incoming,
        record.custom_fields,
        access,
        record.id,
    )


async def custom_filters(
    session: AsyncSession,
    model_key: str,
    params: ListParams,
    company_id: UUID | None,
    access: FieldAudience | None,
) -> tuple[ListParams, list[sa.ColumnElement[bool]]]:
    """`filter[cf.*]` → kriteria (ADR 0014 §6); definisi mengikuti company yang membatasi daftar."""
    rest, terms = split_custom_filters(params)
    if not terms:
        return params, []
    if access is None:
        raise NotFilterable()
    if company_id is None and (ctx := get_context()) is not None:
        company_id = ctx.company_id
    criteria = await CustomFieldService(session).filter_criteria(
        model_key, company_id, terms, access, from_query=True
    )
    return rest, [criteria]


async def read_custom_fields(
    session: AsyncSession, records: Sequence[BaseRecord], access: FieldAudience
) -> list[dict[str, Any]]:
    """Nilai field kustom yang boleh dilihat pemanggil, seurutan `records` (satu model)."""
    if not records:
        return []
    return await CustomFieldService(session).serialize_many(
        model_key_of(type(records[0])),
        [(_company_of(r), r.custom_fields) for r in records],
        access,
    )


async def read_records[R: RecordRead](
    schema: type[R], records: Sequence[BaseRecord], session: AsyncSession, access: FieldAudience
) -> list[R]:
    """Record → schema baca, termasuk field kustom yang boleh dilihat pemanggil dan nama target
    rujukan bila schema punya field `<kolom>_label`. Schema detail yang punya `lines` (bawaan `[]`)
    ikut diisi baris dokumennya."""
    if not records:
        return []
    values = await read_custom_fields(session, records, access)
    names = {
        column: await reference_labels(session, key, {getattr(r, column) for r in records})
        for column, key in references_of(type(records[0])).items()
        if f"{column}_label" in schema.model_fields
    }
    result = [
        schema.model_validate(record).model_copy(
            update={"custom_fields": custom}
            | {f"{c}_label": found.get(getattr(record, c)) for c, found in names.items()}
        )
        for record, custom in zip(records, values, strict=True)
    ]
    spec = lines_of(type(records[0]))
    if spec is None or "lines" not in schema.model_fields:
        return result
    lines = DocumentLines(session, type(records[0]), spec)
    return [
        item.model_copy(update={"lines": await lines.read(record.id)})
        for item, record in zip(result, records, strict=True)
    ]


def _company_of(record: BaseRecord) -> UUID | None:
    company_id: UUID | None = getattr(record, "company_id", None)
    return company_id


def page_meta(result: ListResult[Any]) -> dict[str, Any]:
    """Isi `ListPage` (tanpa `items`) dari hasil grammar list."""
    return {
        "page": result.page,
        "page_size": result.page_size,
        "has_more": result.has_more,
        "total": result.total,
        "total_exact": result.total_exact,
        "groups": result.groups,
        "groups_truncated": result.groups_truncated,
    }


def model_key_of(model: type[BaseRecord]) -> str:
    """Kunci model (`<modul>.<entitas>`) dari model yang boleh diberi field kustom."""
    return str(model.__custom_fields_model__)  # type: ignore[attr-defined]


class ResourceRepository[T: BaseRecord](TenantRepository[T]):
    """Daftar via grammar list standar (`framework.list_query`) di atas `select()`."""

    default_sort: tuple[str, ...] = ("code", "id")

    async def search(
        self,
        params: ListParams,
        permissions: frozenset[str],
        *criteria: sa.ColumnElement[bool],
        **parents: UUID | None,
    ) -> ListResult[T]:
        """`parents` = filter induk endpoint daftar, mis. `company_id`; None = tidak dibatasi."""
        await ensure_tenant_bound(self.session)
        within = [getattr(self.model, k) == v for k, v in parents.items() if v is not None]
        query = apply_list_query(
            self.select().where(*criteria, *within),
            self.model.__ui__,  # type: ignore[attr-defined]
            params,
            permissions=permissions,
            default_sort=self.default_sort,
            model=self.model,
        )
        return await query.execute(self.session)

    async def referenced_many(self, record_ids: Collection[UUID]) -> dict[UUID, T]:
        """`referenced` untuk banyak target dalam satu query (baris dokumen), dikunci urut id."""
        await ensure_tenant_bound(self.session)
        await prepare_quota_lock(self.session, "reference lock")
        stmt = self.select().where(self.model.id.in_(record_ids)).order_by(self.model.id)
        rows = await self.session.scalars(stmt.with_for_update(read=True, key_share=True))
        return {row.id: row for row in rows}

    async def locked(self, record_id: UUID, *, for_delete: bool = False) -> T | None:
        """Baris terbaru yang terlihat pemanggil, dikunci sampai transaksi selesai. Tunggu dibatasi
        (3 detik → 409); `key_share`: baris lain yang merujuknya (FK) tidak saling menunggu.
        `for_delete`: penulis rujukan (`referenced`) justru ditunggu. Untuk baris dokumen,
        dokumennya dikunci lebih dulu."""
        await ensure_tenant_bound(self.session)
        await prepare_quota_lock(self.session, "record lock")
        query = self.select().where(self.model.id == record_id)
        if document_owners(self.model):
            line = (await self.session.scalars(query)).one_or_none()
            if line is None:
                return None
            await lock_documents_of(self.session, line)
        stmt = query.with_for_update(key_share=not for_delete)
        rows = await self.session.scalars(stmt.execution_options(populate_existing=True))
        return rows.one_or_none()

    async def referenced(self, record_id: UUID) -> T | None:
        """Target rujukan yang terlihat, dijaga dari penghapusan sampai transaksi selesai.
        Penghapusan yang sedang berjalan ditunggu (paling lama 3 detik → 409), lalu targetnya tidak
        ditemukan. Kuncinya sama dengan kunci FK."""
        await ensure_tenant_bound(self.session)
        await prepare_quota_lock(self.session, "reference lock")
        stmt = self.select().where(self.model.id == record_id)
        rows = await self.session.scalars(stmt.with_for_update(read=True, key_share=True))
        return rows.one_or_none()

    async def shared(self, record_id: UUID) -> T | None:
        """Seperti `referenced`, tetapi perubahan baris itu juga ditahan sampai transaksi selesai,
        dan yang dikembalikan keadaan terbaru: untuk menyalin nilainya (`__inherits__`)."""
        await ensure_tenant_bound(self.session)
        await prepare_quota_lock(self.session, "reference lock")
        stmt = self.select().where(self.model.id == record_id).with_for_update(read=True)
        rows = await self.session.scalars(stmt.execution_options(populate_existing=True))
        return rows.one_or_none()


class ResourceService[T: BaseRecord, C: BaseModel, U: BaseModel]:
    """Subclass: `class ContactService(ResourceService[Contact, ContactCreate, ContactUpdate])`
    dengan `repository = ContactRepository`."""

    repository: type[ResourceRepository[T]]

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.records = self.repository(session)
        self.model_key = model_key_of(self.repository.model)
        spec = lines_of(self.repository.model)
        self.lines = DocumentLines(session, self.repository.model, spec) if spec else None

    async def validate(self, values: Mapping[str, Any], record: T | None) -> None:
        """Aturan modul atas `values` yang akan disimpan (create: `record` None; update: hanya
        kolom yang berubah). Rujukan (`FieldUI(ref=...)`) sudah diperiksa sebelumnya. `code` masih
        None bila nomornya akan diambil dari seri penomoran."""

    async def prepare_lines(
        self, values: dict[str, Any], lines: list[dict[str, Any]], record: T | None
    ) -> None:
        """Dokumen berbaris (ADR 0024): isi kolom `computed` di `lines` (keadaan akhir semua baris,
        juga saat hanya kepala yang diubah) dan di `values`. Semua kolom `ModelUI.computed` dan
        `LinesUI.computed` datang kosong dan wajib diisi setiap kali (selain itu ValueError).
        Galat baris: `RecordLinesInvalid`.
        Tidak boleh menambah, membuang, atau mengurutkan baris, dan tidak boleh mengubah `id` atau
        kolom rujukan (`FieldUI(ref=...)`), di baris maupun di `values`: rujukan sudah diperiksa
        sebelum kait ini, jadi perubahannya ditolak sebagai galat program (ValueError).
        Dipanggil sebelum `validate`."""

    async def before_delete(self, record: T) -> None:
        """Aturan modul sebelum soft delete. Baris sudah dikunci, dan pemakaian oleh sumber daya
        terdaftar (`FieldUI(ref=...)`) sudah diperiksa."""

    async def before_submit(self, record: T) -> None:
        """Aturan modul sebelum diajukan untuk disetujui, mis. dokumen wajib punya baris. Baris
        `record` sudah dikunci: jangan mengunci dokumen lain atau mengambil nomor seri di sini."""

    async def prepare_submit(self, record_id: UUID, *, expected_version: int) -> T:
        """Syarat pengajuan (404 → 403 → 409 → aturan modul). Baris dikunci, jadi yang diajukan
        persis versi yang dilihat pengaju. Status diubah engine (`approval.submission`)."""
        record = await self.records.locked(record_id)
        if record is None:
            raise RecordNotFound()
        self.records.check_write_scope(lambda attr: getattr(record, attr))
        if record.version != expected_version:
            raise VersionConflict()
        if self.lines and len(await self.lines.load(record.id)) < self.lines.spec.min:
            raise RecordLinesInvalid([LineIssue("record.lines_min")])
        await self.before_submit(record)
        return record

    async def _next_code(self, values: Mapping[str, Any]) -> str:
        """Kode dari seri penomoran milik model ini (`__numbered__`, ADR 0021 §7). Diambil terakhir
        agar kunci seri ditahan sesingkat mungkin; scope penulis sudah diperiksa pemanggil."""
        from app.modules.numbering.service import NumberingService  # lokal: impor melingkar

        model: Any = self.repository.model
        company_id: UUID = values["company_id"]
        branch = scope_columns(model).get("branch")

        async def taken(codes: Collection[str]) -> set[str]:
            # Tanpa scope: kode unik per company, juga terhadap cabang yang tidak terlihat penulis.
            rows = await self.session.scalars(
                sa.select(model.code).where(
                    model.tenant_id == await ensure_tenant_bound(self.session),
                    model.company_id == company_id,
                    model.deleted_at.is_(None),
                    model.code.in_(codes),
                )
            )
            return set(rows)

        # Kunci seri maupun kode yang sedang diimpor orang lain ditunggu maks. 3 detik → 409, agar
        # satu impor panjang tidak menahan semua penyimpanan bernomor beserta koneksinya.
        await prepare_quota_lock(self.session, "numbering")
        return await NumberingService(self.session).next_number(
            self.model_key, company_id, values.get(branch) if branch else None, taken=taken
        )

    async def _inherited(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Kolom `__inherits__` dari induk yang terlihat pemanggil (ADR 0021 §3)."""
        inherits = getattr(self.repository.model, "__inherits__", None)
        if inherits is None:
            return {}
        link, columns = inherits
        key = references_of(self.repository.model)[link]
        parent = await resources.require(key).repository(self.session).shared(values[link])
        company_id = values.get("company_id")
        if parent is None or company_of(parent, company_id) != company_id:
            raise RecordReferenceInvalid()
        return {column: getattr(parent, column) for column in columns}

    async def _pass_on(self, record: T, changed: Mapping[str, Any]) -> None:
        """Teruskan kolom cakupan yang berubah ke semua rincian, juga yang ada di Recycle Bin dan
        di luar scope penulis: cabang rincian selalu sama dengan cabang induknya."""
        for child, link in recycle_children(type(record)):
            inherits = getattr(child, "__inherits__", None)
            if inherits is None or inherits[0] != link:
                continue
            columns = changed.keys() & set(inherits[1])
            if not columns:
                continue
            model: Any = child
            stmt = sa.select(model).where(
                getattr(model, link) == record.id,
                model.tenant_id == await ensure_tenant_bound(self.session),
            )
            stmt = stmt.order_by(model.id).with_for_update(key_share=True)
            rows = await self.session.scalars(stmt.execution_options(populate_existing=True))
            for row in rows:
                for column in columns:
                    setattr(row, column, changed[column])
            await self.session.flush()

    async def _check(
        self, values: dict[str, Any], record: T | None, lines: LineSet | None = None
    ) -> None:
        company_id = values.get("company_id") if record is None else _company_of(record)
        await check_references(self.session, self.repository.model, values, company_id)
        if self.lines and lines is not None:
            await self.lines.check_references(lines, company_id)
            await self._prepare(values, lines, record)
        await self.validate(values, record)
        # Hasil hitungan di kepala (`prepare_lines`/`validate`) yang tidak muat di kolomnya.
        model = self.repository.model
        if too_large := out_of_range(model, quantized(model, values)):
            raise RecordFieldInvalid(too_large[0], "record.number_too_large")

    async def _prepare(self, values: dict[str, Any], lines: LineSet, record: T | None) -> None:
        """`prepare_lines`, dengan angka kepala sebulat kolomnya sebelum dan sesudahnya."""
        model = self.repository.model
        references = references_of(model)

        def referenced() -> list[Any]:
            return [values.get(c, getattr(record, c, None)) for c in references]

        values.update(quantized(model, values))
        before = referenced()
        computed = model.__ui__.computed  # type: ignore[attr-defined]
        for column in computed:
            values.pop(column, None)
        await self.prepare_lines(values, lines.rows, record)
        if referenced() != before:
            raise ValueError("prepare_lines must not change reference columns")
        if unset := [c for c in computed if values.get(c) is None]:
            raise ValueError(f"prepare_lines must set computed columns: {unset}")
        values.update(quantized(model, values))
        assert self.lines is not None
        line = self.lines.model
        issues = [
            LineIssue("record.number_too_large", index, column)
            for index, row in enumerate(lines.rows)
            for column in out_of_range(line, quantized(line, row))
        ]
        if issues:
            raise RecordLinesInvalid(issues)

    def _attach(self, lines: LineSet | None) -> dict[str, Any]:
        """Argumen tambahan repository; kosong bagi sumber daya tanpa baris."""
        if self.lines is None or lines is None:
            return {}
        return {"attach": self.lines.writer(lines)}

    async def get(self, record_id: UUID) -> T:
        record = await self.records.get(record_id)
        if record is None:
            raise RecordNotFound()
        return record

    async def list(
        self,
        params: ListParams = DEFAULT_LIST_PARAMS,
        permissions: frozenset[str] = frozenset(),
        *,
        access: FieldAudience | None = None,
        **parents: UUID | None,
    ) -> ListResult[T]:
        """Tanpa `parents`: semua yang terlihat (company aktif & scope membatasi otomatis)."""
        params, custom = await custom_filters(
            self.session, self.model_key, params, parents.get("company_id"), access
        )
        return await self.records.search(params, permissions, *custom, **parents)

    async def create(self, data: C, *, access: FieldAudience | None = None) -> T:
        skip = {"custom_fields"} | ({"lines"} if self.lines else set())
        values = data.model_dump(exclude=skip)
        values |= await self._inherited(values)
        self.records.check_create_scope(values)  # scope.denied sebelum cek referensi
        lines = self.lines.draft([], getattr(data, "lines", None) or []) if self.lines else None
        await self._check(values, None, lines)
        values |= await custom_values(
            self.session,
            self.model_key,
            values.get("company_id"),
            getattr(data, "custom_fields", None),
            None,
            access,
            None,
        )
        if is_numbered(self.repository.model) and values.get("code") is None:
            values["code"] = await self._next_code(values)
        with reopen_on_change():  # baris baru mengubah isi dokumennya (#341)
            write = self.records.create(values, **self._attach(lines))
            return await saved(write, self.repository.model)

    async def update(
        self,
        record_id: UUID,
        data: U,
        *,
        expected_version: int,
        access: FieldAudience | None = None,
    ) -> T:
        skip = {"custom_fields"} | ({"lines"} if self.lines else set())
        values = data.model_dump(exclude_unset=True, exclude=skip)
        record = await self.get(record_id)
        # Terlihat belum tentu boleh ditulis (scope gudang saja): scope.denied sebelum aturan field.
        self.records.check_write_scope(lambda attr: getattr(record, attr))
        custom = await custom_changes(
            self.session, record, getattr(data, "custom_fields", None), access, expected_version
        )
        self.records.check_write_scope(
            lambda attr: values[attr] if attr in values else getattr(record, attr)
        )
        lines = None
        if self.lines:
            existing = await self.lines.load(record.id)
            lines = self.lines.draft(existing, getattr(data, "lines", None))
        await self._check(values, record, lines)
        # Baris ini bisa sedang dikunci impor yang merujuknya: tunggu paling lama 3 detik (409).
        await prepare_quota_lock(self.session, "record update")
        # Persetujuan gugur bila isinya benar-benar berubah (ADR 0021 §8).
        scoped = scope_columns(type(record)).values()
        before = {c: getattr(record, c) for c in scoped if c in values}
        with reopen_on_change():
            write = self.records.update(
                record_id,
                values | custom,
                expected_version=expected_version,
                **self._attach(lines),
            )
            record = await saved(write, self.repository.model)
        if moved := {c: values[c] for c, old in before.items() if values[c] != old}:
            await self._pass_on(record, moved)
        return record

    async def soft_delete(self, record_id: UUID, *, expected_version: int) -> UUID:
        record = await self.get(record_id)  # 404 bila di luar scope/tenant, sebelum aturan modul
        self.records.check_write_scope(lambda attr: getattr(record, attr))
        await self.ensure_unused(record_id)
        await self.before_delete(record)
        with reopen_on_change():
            return await self.records.soft_delete(record_id, expected_version=expected_version)

    async def ensure_unused(self, record_id: UUID) -> None:
        """Kunci baris untuk dihapus, lalu tolak (409) selama data aktif lain masih merujuknya."""
        if await self.records.locked(record_id, for_delete=True) is None:
            raise RecordNotFound()  # dihapus transaksi lain selagi menunggu kunci
        if kinds := await used_by(self.session, self.model_key, record_id):
            raise RecordInUse(kinds)
