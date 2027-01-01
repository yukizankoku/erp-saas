"""Service modul org: validasi domain, konsistensi company/branch/warehouse, pengaturan company.

Input tervalidasi oleh schema (NPWP, zona waktu, mata uang). Service tidak commit: transaksi milik
pemanggil (dependency sesi). Setelah error dari service, sesi wajib di-rollback oleh pemanggil.
"""

import contextlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.business_date import business_date, resolve_timezone
from app.core.config import Settings
from app.core.ports.providers import get_storage
from app.core.ports.storage import ObjectStorage, PresignedUrl
from app.core.tenancy.context import get_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.attachments.service import claim_external_upload, reserve_external_upload
from app.framework.custom_fields.visibility import FieldAudience
from app.framework.errors import (
    InvalidInput,
    RecordInUse,
    RecordNotFound,
    ScopeDenied,
)
from app.framework.list_query import (
    DEFAULT_LIST_PARAMS,
    ListParams,
    ListResult,
)
from app.framework.recycle import (
    release_replaced_storage_key,
    storage_key_allowed,
    storage_key_reusable,
)
from app.framework.repository import Page
from app.framework.resource import (
    ResourceService,
    custom_changes,
    custom_filters,
    custom_values,
    saved,
)
from app.framework.resource_registry import Resource, resources, used_by
from app.modules.org import custom_fields as _custom_fields  # noqa: F401  # registrasi model
from app.modules.org.labels import EXAMPLES, FIELD_LABELS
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
    """Hanya seed dan test (role owner); kode aplikasi memakai `register_tenant`."""
    tenant = Tenant(name=name, slug=slug)
    if id is not None:
        tenant.id = id
    session.add(tenant)
    await session.flush()
    return tenant


CREATE_TENANT_SQL = sa.text("SELECT platform_create_tenant(:name, :slug)")


async def register_tenant(session: AsyncSession, *, name: str, slug: str) -> Tenant:
    """Tenant baru lewat fungsi terbatas `platform_create_tenant` (ADR 0022): satu-satunya cara role
    runtime membuat tenant. Hanya untuk `iam.provisioning.provision_tenant`."""
    tenant_id = await session.scalar(CREATE_TENANT_SQL, {"name": name, "slug": slug})
    return await session.get_one(Tenant, tenant_id)


StorageProvider = Callable[[], ObjectStorage]


class CompanyService:
    repository = CompanyRepository

    def __init__(
        self, session: AsyncSession, storage_provider: StorageProvider = get_storage
    ) -> None:
        self.session = session
        # Malas: storage hanya diperlukan operasi logo, bukan setiap operasi company.
        self.storage_provider = storage_provider
        self.companies = CompanyRepository(session)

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
        params, custom = await custom_filters(self.session, "org.company", params, None, access)
        return await self.companies.search(params, permissions, *custom)

    async def choices(self, page: int, page_size: int) -> ListResult[Company]:
        """Perusahaan dalam cakupan pemanggil. Tanpa cari, urut, dan filter: hasil saringan bisa
        membocorkan field yang tidak dikirim (mis. NPWP)."""
        params = ListParams(page=page, page_size=page_size)
        return await self.companies.search(params, frozenset())

    async def create(
        self,
        data: CompanyCreate,
        *,
        access: FieldAudience | None = None,
    ) -> Company:
        values = data.model_dump(exclude={"custom_fields"})
        self.companies.check_create_scope(values)  # scope.denied sebelum aturan field kustom
        values |= await custom_values(
            self.session, "org.company", None, data.custom_fields, None, access, None
        )
        company = await saved(self.companies.create(values))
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
        self, company_id: UUID, content_type: str, size: int, settings: Settings
    ) -> tuple[str, PresignedUrl]:
        """Izin & scope sama dengan PATCH company. Kunci dibuat server, tak pernah dari klien.
        Batas laju & kuota sama dengan tiket lampiran (#247); pemanggil wajib commit."""
        await self.require_full_company(company_id)
        key = new_logo_key(company_id, content_type)
        await reserve_external_upload(
            self.session,
            settings=settings,
            parent_model=Company.__attachment_parent__,
            parent_id=company_id,
            size_bytes=size,
            external_key=key,
        )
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

    async def require_full_company(self, company_id: UUID) -> None:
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
        await self.require_full_company(company_id)
        values = data.model_dump(exclude_unset=True, exclude={"custom_fields"})
        # Nilai lama (field kustom, logo) hanya sah bila dibaca pada versi `expected_version`
        # (dicek `custom_changes`): UPDATE ber-versi (StaleDataError → 409) lalu menjamin tak ada
        # penulis lain di antaranya; 409 → transaksi batal dan penjadwalan GC ikut batal.
        current = await self.get(company_id)
        values |= await custom_changes(
            self.session, current, data.custom_fields, access, expected_version
        )
        old_logo: str | None = None
        new_logo: str | None = None
        if "logo_key" in values:
            old_logo = current.logo_key
            if values["logo_key"] != old_logo:  # kirim ulang nilai sama tak pernah ditolak
                await self._check_logo_key(company_id, values["logo_key"])
                new_logo = values["logo_key"]
        company = await saved(
            self.companies.update(company_id, values, expected_version=expected_version)
        )
        # Setelah UPDATE (urutan kunci sama dengan purge: induk lalu baris lampiran). Tiket yang
        # sudah kedaluwarsa ditolak: objeknya milik GC (#247).
        if new_logo and not await claim_external_upload(self.session, new_logo):
            raise InvalidInput()
        # Logo lama yang diganti/dikosongkan → objeknya dihapus GC lampiran setelah commit (#157).
        await release_replaced_storage_key(self.session, company, "logo_key", old_logo)
        return company

    async def soft_delete(self, company_id: UUID, *, expected_version: int) -> UUID:
        # Visibilitas & scope tulis dicek sebelum cek anak: tak terlihat → 404; scope cabang saja →
        # 403 (bukan 409 `record.in_use`). Seperti `check_write_scope`: konteks tanpa DataScope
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
        if await self.companies.locked(company_id, for_delete=True) is None:
            raise RecordNotFound()  # dihapus transaksi lain selagi menunggu kunci
        if kinds := await used_by(self.session, "org.company", company_id):
            raise RecordInUse(kinds)
        return await self.companies.soft_delete(company_id, expected_version=expected_version)

    async def get_settings(self, company_id: UUID) -> dict[str, Any]:
        return dict((await self.get(company_id)).settings)

    async def update_settings(
        self, company_id: UUID, patch: dict[str, Any], *, expected_version: int
    ) -> dict[str, Any]:
        """Merge dangkal (kunci level atas di `patch` menimpa); selalu meng-assign dict baru."""
        await self.require_full_company(company_id)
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


class BranchService(ResourceService[Branch, BranchCreate, BranchUpdate]):
    repository = BranchRepository
    records: BranchRepository

    async def list_by_company(
        self, company_id: UUID, *, page: int = 1, page_size: int = 50
    ) -> Page[Branch]:
        return await self.records.list_by_company(company_id, page=page, page_size=page_size)

    async def effective_timezone(self, branch: Branch) -> str:
        """Zona waktu cabang; bila kosong, ikut company."""
        if branch.timezone:
            return branch.timezone
        company = await CompanyRepository(self.session).get(branch.company_id)
        if company is None:
            raise RecordNotFound()
        return company.timezone

    async def business_date_for(
        self, company_id: UUID, branch_id: UUID | None = None, at: datetime | None = None
    ) -> date:
        """Tanggal bisnis `at` (aware; default sekarang UTC) di zona efektif branch → company."""
        company = await CompanyRepository(self.session).get(company_id)
        if company is None:
            raise RecordNotFound()
        branch_tz: str | None = None
        if branch_id is not None:
            branch = await self.get(branch_id)
            if branch.company_id != company_id:
                raise RecordNotFound()
            branch_tz = branch.timezone
        return business_date(at or datetime.now(UTC), resolve_timezone(branch_tz, company.timezone))


class WarehouseService(ResourceService[Warehouse, WarehouseCreate, WarehouseUpdate]):
    """Cabang wajib satu company: `check_references`; FK 3 kolom di DB sabuk kedua."""

    repository = WarehouseRepository
    records: WarehouseRepository

    async def list_by_company(
        self, company_id: UUID, *, page: int = 1, page_size: int = 50
    ) -> Page[Warehouse]:
        return await self.records.list_by_company(company_id, page=page, page_size=page_size)


for _key, _service in (
    ("org.company", CompanyService),
    ("org.branch", BranchService),
    ("org.warehouse", WarehouseService),
):
    resources.register(Resource(_key, _service, FIELD_LABELS[_key], EXAMPLES[_key]))
