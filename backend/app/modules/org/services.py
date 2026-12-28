"""Service modul org: validasi domain, konsistensi company/branch/warehouse, pengaturan company.

Input tervalidasi oleh schema (NPWP, zona waktu, mata uang). Service tidak commit: transaksi milik
pemanggil (dependency sesi). Setelah error dari service, sesi wajib di-rollback oleh pemanggil.
"""

import contextlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.business_date import business_date, resolve_timezone
from app.core.ports.providers import get_storage
from app.core.ports.storage import ObjectStorage, PresignedUrl
from app.core.tenancy.context import get_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.attachments.service import soft_delete_for_parent
from app.framework.custom_fields.errors import NotFilterable
from app.framework.custom_fields.service import CustomFieldService
from app.framework.custom_fields.visibility import FieldAudience
from app.framework.errors import (
    CodeConflict,
    InvalidInput,
    RecordInUse,
    RecordNotFound,
    RecordReferenceInvalid,
    ScopeDenied,
    VersionConflict,
)
from app.framework.list_query import (
    DEFAULT_LIST_PARAMS,
    ListParams,
    ListResult,
    split_custom_filters,
)
from app.framework.recycle import (
    release_replaced_storage_key,
    storage_key_allowed,
    storage_key_reusable,
)
from app.framework.repository import UNIQUE_VIOLATION, Page
from app.modules.org import custom_fields as _custom_fields  # noqa: F401  # registrasi model
from app.modules.org.logo import (
    LOGO_TYPES,
    LOGO_UPLOAD_URL_TTL_SECONDS,
    logo_content_type,
    new_logo_key,
    verify_logo_object,
)
from app.modules.org.models import Branch, Company, Tenant, Warehouse
from app.modules.org.repositories import BranchRepository, CompanyRepository, WarehouseRepository
from app.modules.org.schemas import (
    BranchCreate,
    BranchUpdate,
    CompanyCreate,
    CompanyUpdate,
    WarehouseCreate,
    WarehouseUpdate,
    validate_settings,
)


@dataclass(frozen=True, slots=True)
class OrgUnitCounts:
    companies: int
    branches: int
    warehouses: int


async def count_org_units(session: AsyncSession) -> OrgUnitCounts:
    """Company/cabang/gudang belum dihapus di SELURUH tenant konteks (ADR 0020 §5). API publik.

    Sengaja mengabaikan DataScope dan company aktif: kuota berlaku per tenant, bukan per user.
    """
    tenant_id = await ensure_tenant_bound(session)

    def count(model: type[Company] | type[Branch] | type[Warehouse]) -> sa.ScalarSelect[int]:
        stmt = sa.select(sa.func.count(model.id)).where(
            model.tenant_id == tenant_id, model.deleted_at.is_(None)
        )
        return stmt.scalar_subquery()

    row = (await session.execute(sa.select(count(Company), count(Branch), count(Warehouse)))).one()
    return OrgUnitCounts(companies=row[0], branches=row[1], warehouses=row[2])


async def org_units_exist(
    session: AsyncSession, rows: Iterable[tuple[UUID, UUID | None, UUID | None]]
) -> bool:
    """Semua `(company, cabang, gudang)` ada, belum dihapus, dan sepasang (scope member #65). API
    publik. Sengaja mengabaikan DataScope: pemanggil sudah memeriksa scope aktor."""
    rows = list(rows)
    tenant_id = await ensure_tenant_bound(session)

    async def found(
        model: type[Company] | type[Branch] | type[Warehouse], ids: set[UUID]
    ) -> dict[UUID, UUID]:
        if not ids:
            return {}
        owner = model.id if model is Company else cast(Any, model).company_id
        stmt = sa.select(model.id, owner).where(
            model.tenant_id == tenant_id, model.deleted_at.is_(None), model.id.in_(ids)
        )
        return {row[0]: row[1] for row in await session.execute(stmt)}

    companies = await found(Company, {c for c, _, _ in rows})
    branches = await found(Branch, {b for _, b, _ in rows if b is not None})
    warehouses = await found(Warehouse, {w for _, _, w in rows if w is not None})
    return all(
        c in companies
        and (b is None or branches.get(b) == c)
        and (w is None or warehouses.get(w) == c)
        for c, b, w in rows
    )


async def find_tenants(session: AsyncSession, ref: str) -> list[tuple[UUID, str, str]]:
    """`(id, slug, name)` semua tenant yang id **atau** slug-nya = `ref` (tooling platform).

    Bisa lebih dari satu (slug menyerupai UUID tenant lain); pemanggil yang memutuskan.
    """
    criterion = Tenant.slug == ref
    with contextlib.suppress(ValueError):
        criterion = sa.or_(criterion, Tenant.id == UUID(ref))
    rows = await session.execute(sa.select(Tenant.id, Tenant.slug, Tenant.name).where(criterion))
    return [(row.id, row.slug, row.name) for row in rows]


async def create_tenant(
    session: AsyncSession, *, name: str, slug: str, id: UUID | None = None
) -> Tenant:
    """Hanya kode platform (signup #26, seed, test); role runtime tidak boleh menulis `tenants`."""
    tenant = Tenant(name=name, slug=slug)
    if id is not None:
        tenant.id = id
    session.add(tenant)
    await session.flush()
    return tenant


def _is_unique_violation(exc: IntegrityError) -> bool:
    return getattr(exc.orig, "sqlstate", None) == UNIQUE_VIOLATION


async def _custom_values(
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


async def _custom_changes(
    session: AsyncSession,
    record: Company | Branch | Warehouse,
    company_id: UUID | None,
    incoming: Mapping[str, Any] | None,
    access: FieldAudience | None,
    expected_version: int,
) -> dict[str, Any]:
    """`_custom_values` untuk update; pemanggil sudah memeriksa scope tulis. Hasilnya memuat nilai
    lama yang digabung, jadi nilai itu wajib dibaca pada versi `expected_version` (selain itu 409,
    sebelum validasi)."""
    if record.version != expected_version:
        raise VersionConflict()
    return await _custom_values(
        session,
        record.__custom_fields_model__,
        company_id,
        incoming,
        record.custom_fields,
        access,
        record.id,
    )


async def _custom_filters(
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
    session: AsyncSession,
    records: Sequence[Company] | Sequence[Branch] | Sequence[Warehouse],
    access: FieldAudience,
) -> list[dict[str, Any]]:
    """Nilai field kustom yang boleh dilihat pemanggil, seurutan `records` (satu model)."""
    if not records:
        return []
    return await CustomFieldService(session).serialize_many(
        records[0].__custom_fields_model__,
        [(getattr(r, "company_id", None), r.custom_fields) for r in records],
        access,
    )


async def company_labels(
    session: AsyncSession, children: Sequence[Branch] | Sequence[Warehouse]
) -> dict[UUID, str]:
    """id perusahaan → nama untuk cabang/gudang yang sudah lolos akses (aturan `branch_labels`)."""
    ids = {c.company_id for c in children}
    if not ids:
        return {}
    tenant_id = await ensure_tenant_bound(session)
    rows = await session.execute(
        sa.select(Company.id, Company.legal_name).where(
            Company.tenant_id == tenant_id, Company.id.in_(ids)
        )
    )
    return {row.id: row.legal_name for row in rows}


async def branch_labels(session: AsyncSession, warehouses: Sequence[Warehouse]) -> dict[UUID, str]:
    """id cabang → nama, untuk cabang yang dirujuk `warehouses` (label referensi, ADR 0019 §3).

    Sengaja tanpa scope/izin cabang dan termasuk yang terhapus; pemanggil hanya boleh mengirim
    gudang yang sudah lolos akses.
    """
    ids = {w.branch_id for w in warehouses if w.branch_id is not None}
    if not ids:
        return {}
    tenant_id = await ensure_tenant_bound(session)
    rows = await session.execute(
        sa.select(Branch.id, Branch.name).where(Branch.tenant_id == tenant_id, Branch.id.in_(ids))
    )
    return {row.id: row.name for row in rows}


ATTACHMENT_PARENT = "org.company"


StorageProvider = Callable[[], ObjectStorage]


class CompanyService:
    def __init__(
        self, session: AsyncSession, storage_provider: StorageProvider = get_storage
    ) -> None:
        self.session = session
        # Malas: storage hanya diperlukan operasi logo, bukan setiap operasi company.
        self.storage_provider = storage_provider
        self.companies = CompanyRepository(session)
        self.branches = BranchRepository(session)
        self.warehouses = WarehouseRepository(session)

    async def get(self, company_id: UUID) -> Company:
        company = await self.companies.get(company_id)
        if company is None:
            raise RecordNotFound()
        return company

    async def list(
        self,
        params: ListParams = DEFAULT_LIST_PARAMS,
        permissions: frozenset[str] = frozenset(),
        *,
        access: FieldAudience | None = None,
    ) -> ListResult[Company]:
        params, custom = await _custom_filters(self.session, "org.company", params, None, access)
        return await self.companies.list_grammar(params, permissions, *custom)

    async def create(
        self,
        data: CompanyCreate,
        *,
        access: FieldAudience | None = None,
    ) -> Company:
        values = data.model_dump(exclude={"custom_fields"})
        self.companies.check_create_scope(values)  # scope.denied sebelum aturan field kustom
        values |= await _custom_values(
            self.session, "org.company", None, data.custom_fields, None, access, None
        )
        try:
            company = await self.companies.create(values)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise CodeConflict() from exc
            raise
        await self._check_logo_key(company.id, company.logo_key)  # id baru setelah create
        return company

    async def _check_logo_key(self, company_id: UUID, key: str | None) -> None:
        """`logo_key` bebas dari klien: wajib di bawah `t/<tenant>/logos/<company_id>/` (#125),
        belum dijadwalkan dihapus GC (#157: logo lama yang sudah diganti tak bisa dipasang lagi),
        dan objeknya sudah terunggah serta valid (#69)."""
        if key is None:
            return
        if not storage_key_allowed(Company, "logo_key", company_id, key):
            raise InvalidInput()
        if not await storage_key_reusable(self.session, key):
            raise InvalidInput()
        await verify_logo_object(self.storage_provider(), key)

    async def request_logo_upload(
        self, company_id: UUID, content_type: str, size: int
    ) -> tuple[str, PresignedUrl]:
        """Izin & scope sama dengan PATCH company. Kunci dibuat server, tak pernah dari klien."""
        await self._require_full_company(company_id)
        key = new_logo_key(company_id, content_type)
        upload = await self.storage_provider().presigned_upload_url(
            key, content_type, size, LOGO_UPLOAD_URL_TTL_SECONDS
        )
        return key, upload

    async def logo_download_url(self, company_id: UUID, expires_in: int) -> PresignedUrl:
        key = (await self.get(company_id)).logo_key
        # Data lama di luar prefiks/tipe tak pernah diberi URL (sama dengan tak ada logo).
        if not key or not storage_key_allowed(Company, "logo_key", company_id, key):
            raise RecordNotFound()
        content_type = logo_content_type(key)
        if content_type is None:
            raise RecordNotFound()
        # Tipe dipaksakan dari ekstensi tervalidasi + nosniff: isi yang ditimpa lewat URL
        # unggahan yang belum kedaluwarsa tetap tak pernah dirender sebagai HTML.
        return await self.storage_provider().presigned_download_url(
            key,
            expires_in,
            response_headers={
                "Content-Disposition": f'inline; filename="logo.{LOGO_TYPES[content_type]}"',
                "Content-Type": content_type,
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def _require_full_company(self, company_id: UUID) -> None:
        """Tulis profil/pengaturan company hanya untuk scope penuh company (fail-closed)."""
        await self.get(company_id)  # 404 bila di luar scope/tenant
        # Tanpa konteks/scope → tolak (fail-closed, sama dengan enablement): penulis tanpa
        # DataScope (job/seed) wajib memasang scope eksplisit, mis. `DataScope` dengan `all=True`.
        ctx = get_context()
        if ctx is None or ctx.scope is None:
            raise ScopeDenied()
        if not ctx.scope.all and company_id not in ctx.scope.full_companies:
            raise ScopeDenied()

    async def update(
        self,
        company_id: UUID,
        data: CompanyUpdate,
        *,
        expected_version: int,
        access: FieldAudience | None = None,
    ) -> Company:
        await self._require_full_company(company_id)
        values = data.model_dump(exclude_unset=True, exclude={"custom_fields"})
        # Nilai lama (field kustom, logo) hanya sah bila dibaca pada versi `expected_version`
        # (dicek `_custom_changes`): UPDATE ber-versi (StaleDataError → 409) lalu menjamin tak ada
        # penulis lain di antaranya; 409 → transaksi batal dan penjadwalan GC ikut batal.
        current = await self.get(company_id)
        values |= await _custom_changes(
            self.session, current, None, data.custom_fields, access, expected_version
        )
        old_logo: str | None = None
        if "logo_key" in values:
            old_logo = current.logo_key
            if values["logo_key"] != old_logo:  # kirim ulang nilai sama tak pernah ditolak
                await self._check_logo_key(company_id, values["logo_key"])
        try:
            company = await self.companies.update(
                company_id, values, expected_version=expected_version
            )
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise CodeConflict() from exc
            raise
        # Logo lama yang diganti/dikosongkan → objeknya dihapus GC lampiran setelah commit (#157).
        await release_replaced_storage_key(self.session, company, "logo_key", old_logo)
        return company

    async def soft_delete(self, company_id: UUID, *, expected_version: int) -> UUID:
        # Visibilitas & scope tulis dicek sebelum cek anak: tak terlihat → 404; scope cabang saja →
        # 403 (bukan 409 `org.in_use`). Seperti `check_write_scope`: konteks tanpa DataScope
        # (job/seed internal) tidak dibatasi; HTTP selalu memasang scope (`require_permission`).
        await self.get(company_id)
        ctx = get_context()
        if (
            ctx is not None
            and ctx.scope is not None
            and not ctx.scope.all
            and company_id not in ctx.scope.full_companies
        ):
            raise ScopeDenied()
        if await self.branches.has_any_for_company(
            company_id
        ) or await self.warehouses.has_any_for_company(company_id):
            raise RecordInUse()
        batch = await self.companies.soft_delete(company_id, expected_version=expected_version)
        # Lampiran company ikut tersembunyi (satu batch; restore memulihkannya).
        await soft_delete_for_parent(self.session, ATTACHMENT_PARENT, company_id, batch_id=batch)
        return batch

    async def get_settings(self, company_id: UUID) -> dict[str, Any]:
        return dict((await self.get(company_id)).settings)

    async def update_settings(
        self, company_id: UUID, patch: dict[str, Any], *, expected_version: int
    ) -> dict[str, Any]:
        """Merge dangkal (kunci level atas di `patch` menimpa); selalu meng-assign dict baru."""
        await self._require_full_company(company_id)
        company = await self.get(company_id)
        merged = {**company.settings, **patch}
        try:
            validate_settings(merged)
        except ValueError as exc:
            raise InvalidInput() from exc
        updated = await self.companies.update(
            company_id, {"settings": merged}, expected_version=expected_version
        )
        return dict(updated.settings)


class BranchService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.companies = CompanyRepository(session)
        self.branches = BranchRepository(session)
        self.warehouses = WarehouseRepository(session)

    async def get(self, branch_id: UUID) -> Branch:
        branch = await self.branches.get(branch_id)
        if branch is None:
            raise RecordNotFound()
        return branch

    async def list(
        self,
        params: ListParams = DEFAULT_LIST_PARAMS,
        permissions: frozenset[str] = frozenset(),
        *,
        company_id: UUID | None = None,
        access: FieldAudience | None = None,
    ) -> ListResult[Branch]:
        """Tanpa `company_id`: semua yang terlihat (company aktif & scope membatasi otomatis)."""
        params, custom = await _custom_filters(
            self.session, "org.branch", params, company_id, access
        )
        return await self.branches.search(params, permissions, *custom, company_id=company_id)

    async def list_by_company(
        self, company_id: UUID, *, page: int = 1, page_size: int = 50
    ) -> Page[Branch]:
        return await self.branches.list_by_company(company_id, page=page, page_size=page_size)

    async def create(
        self,
        data: BranchCreate,
        *,
        access: FieldAudience | None = None,
    ) -> Branch:
        values = data.model_dump(exclude={"custom_fields"})
        self.branches.check_create_scope(values)  # scope.denied sebelum cek referensi
        if await self.companies.get(data.company_id) is None:
            raise RecordReferenceInvalid()
        values |= await _custom_values(
            self.session,
            "org.branch",
            data.company_id,
            data.custom_fields,
            None,
            access,
            None,
        )
        try:
            return await self.branches.create(values)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise CodeConflict() from exc
            raise

    async def update(
        self,
        branch_id: UUID,
        data: BranchUpdate,
        *,
        expected_version: int,
        access: FieldAudience | None = None,
    ) -> Branch:
        values = data.model_dump(exclude_unset=True, exclude={"custom_fields"})
        branch = await self.get(branch_id)
        self.branches.check_write_scope(lambda attr: getattr(branch, attr))
        values |= await _custom_changes(
            self.session, branch, branch.company_id, data.custom_fields, access, expected_version
        )
        try:
            return await self.branches.update(branch_id, values, expected_version=expected_version)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise CodeConflict() from exc
            raise

    async def soft_delete(self, branch_id: UUID, *, expected_version: int) -> UUID:
        branch = await self.get(branch_id)  # 404 bila di luar scope/tenant, sebelum cek anak
        self.branches.check_write_scope(lambda attr: getattr(branch, attr))
        if await self.warehouses.has_any_for_branch(branch_id):
            raise RecordInUse()
        return await self.branches.soft_delete(branch_id, expected_version=expected_version)

    async def effective_timezone(self, branch: Branch) -> str:
        """Zona waktu cabang; bila kosong, ikut company."""
        if branch.timezone:
            return branch.timezone
        company = await self.companies.get(branch.company_id)
        if company is None:
            raise RecordNotFound()
        return company.timezone

    async def business_date_for(
        self, company_id: UUID, branch_id: UUID | None = None, at: datetime | None = None
    ) -> date:
        """Tanggal bisnis `at` (aware; default sekarang UTC) di zona efektif branch → company."""
        company = await self.companies.get(company_id)
        if company is None:
            raise RecordNotFound()
        branch_tz: str | None = None
        if branch_id is not None:
            branch = await self.get(branch_id)
            if branch.company_id != company_id:
                raise RecordNotFound()
            branch_tz = branch.timezone
        return business_date(at or datetime.now(UTC), resolve_timezone(branch_tz, company.timezone))


class WarehouseService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.companies = CompanyRepository(session)
        self.branches = BranchRepository(session)
        self.warehouses = WarehouseRepository(session)

    async def get(self, warehouse_id: UUID) -> Warehouse:
        warehouse = await self.warehouses.get(warehouse_id)
        if warehouse is None:
            raise RecordNotFound()
        return warehouse

    async def list(
        self,
        params: ListParams = DEFAULT_LIST_PARAMS,
        permissions: frozenset[str] = frozenset(),
        *,
        company_id: UUID | None = None,
        branch_id: UUID | None = None,
        access: FieldAudience | None = None,
    ) -> ListResult[Warehouse]:
        """Tanpa `company_id`: semua yang terlihat (company aktif & scope membatasi otomatis)."""
        params, custom = await _custom_filters(
            self.session, "org.warehouse", params, company_id, access
        )
        return await self.warehouses.search(
            params, permissions, *custom, company_id=company_id, branch_id=branch_id
        )

    async def list_by_company(
        self, company_id: UUID, *, page: int = 1, page_size: int = 50
    ) -> Page[Warehouse]:
        return await self.warehouses.list_by_company(company_id, page=page, page_size=page_size)

    async def _check_branch(self, company_id: UUID, branch_id: UUID | None) -> None:
        """Cabang harus ada (aktif) dan milik company yang sama; DB (FK 3 kolom) sabuk kedua."""
        if branch_id is None:
            return
        branch = await self.branches.get(branch_id)
        if branch is None or branch.company_id != company_id:
            raise RecordReferenceInvalid()

    async def create(
        self,
        data: WarehouseCreate,
        *,
        access: FieldAudience | None = None,
    ) -> Warehouse:
        values = data.model_dump(exclude={"custom_fields"})
        self.warehouses.check_create_scope(values)  # scope.denied sebelum cek referensi
        if await self.companies.get(data.company_id) is None:
            raise RecordReferenceInvalid()
        await self._check_branch(data.company_id, data.branch_id)
        values |= await _custom_values(
            self.session,
            "org.warehouse",
            data.company_id,
            data.custom_fields,
            None,
            access,
            None,
        )
        try:
            return await self.warehouses.create(values)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise CodeConflict() from exc
            raise

    async def update(
        self,
        warehouse_id: UUID,
        data: WarehouseUpdate,
        *,
        expected_version: int,
        access: FieldAudience | None = None,
    ) -> Warehouse:
        values = data.model_dump(exclude_unset=True, exclude={"custom_fields"})
        warehouse = await self.get(warehouse_id)
        # Terlihat belum tentu boleh ditulis (scope gudang saja): scope.denied sebelum aturan field.
        self.warehouses.check_write_scope(lambda attr: getattr(warehouse, attr))
        values |= await _custom_changes(
            self.session,
            warehouse,
            warehouse.company_id,
            data.custom_fields,
            access,
            expected_version,
        )
        if "branch_id" in values:
            self.warehouses.check_write_scope(
                lambda attr: values[attr] if attr in values else getattr(warehouse, attr)
            )
            await self._check_branch(warehouse.company_id, values["branch_id"])
        try:
            return await self.warehouses.update(
                warehouse_id, values, expected_version=expected_version
            )
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise CodeConflict() from exc
            raise

    async def soft_delete(self, warehouse_id: UUID, *, expected_version: int) -> UUID:
        return await self.warehouses.soft_delete(warehouse_id, expected_version=expected_version)
