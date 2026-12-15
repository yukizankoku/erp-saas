"""Service modul org: validasi domain, konsistensi company/branch/warehouse, pengaturan company.

Input tervalidasi oleh schema (NPWP, zona waktu, mata uang). Service tidak commit: transaksi milik
pemanggil (dependency sesi). Setelah error dari service, sesi wajib di-rollback oleh pemanggil.
"""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import get_context
from app.framework.custom_fields.service import CustomFieldService
from app.framework.custom_fields.visibility import FieldAudience
from app.framework.errors import (
    CodeConflict,
    InvalidInput,
    RecordInUse,
    RecordNotFound,
    RecordReferenceInvalid,
    ScopeDenied,
)
from app.framework.repository import UNIQUE_VIOLATION, Page
from app.modules.org import custom_fields as _custom_fields  # noqa: F401  # registrasi model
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


class CompanyService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.companies = CompanyRepository(session)
        self.branches = BranchRepository(session)
        self.warehouses = WarehouseRepository(session)

    async def get(self, company_id: UUID) -> Company:
        company = await self.companies.get(company_id)
        if company is None:
            raise RecordNotFound()
        return company

    async def list(self, *, page: int = 1, page_size: int = 50) -> Page[Company]:
        return await self.companies.list(page=page, page_size=page_size)

    async def create(
        self,
        data: CompanyCreate,
        *,
        custom_fields: Mapping[str, Any] | None = None,
        access: FieldAudience | None = None,
    ) -> Company:
        values = data.model_dump()
        values |= await _custom_values(
            self.session, "org.company", None, custom_fields, None, access, values.get("id")
        )
        try:
            return await self.companies.create(values)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise CodeConflict() from exc
            raise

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
        custom_fields: Mapping[str, Any] | None = None,
        access: FieldAudience | None = None,
    ) -> Company:
        await self._require_full_company(company_id)
        values = data.model_dump(exclude_unset=True)
        if access is not None:
            existing = (await self.get(company_id)).custom_fields
            values |= await _custom_values(
                self.session, "org.company", None, custom_fields, existing, access, company_id
            )
        elif custom_fields:
            raise ValueError("custom_fields requires the caller's access context")
        try:
            return await self.companies.update(
                company_id, values, expected_version=expected_version
            )
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise CodeConflict() from exc
            raise

    async def soft_delete(self, company_id: UUID, *, expected_version: int) -> UUID:
        if await self.branches.has_any_for_company(
            company_id
        ) or await self.warehouses.has_any_for_company(company_id):
            raise RecordInUse()
        return await self.companies.soft_delete(company_id, expected_version=expected_version)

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
        self, *, page: int = 1, page_size: int = 50, company_id: UUID | None = None
    ) -> Page[Branch]:
        """Tanpa `company_id`: semua yang terlihat (company aktif & scope membatasi otomatis)."""
        if company_id is not None:
            return await self.branches.list_by_company(company_id, page=page, page_size=page_size)
        return await self.branches.list(page=page, page_size=page_size)

    async def list_by_company(
        self, company_id: UUID, *, page: int = 1, page_size: int = 50
    ) -> Page[Branch]:
        return await self.branches.list_by_company(company_id, page=page, page_size=page_size)

    async def create(
        self,
        data: BranchCreate,
        *,
        custom_fields: Mapping[str, Any] | None = None,
        access: FieldAudience | None = None,
    ) -> Branch:
        values = data.model_dump()
        self.branches.check_create_scope(values)  # scope.denied sebelum cek referensi
        if await self.companies.get(data.company_id) is None:
            raise RecordReferenceInvalid()
        values |= await _custom_values(
            self.session,
            "org.branch",
            data.company_id,
            custom_fields,
            None,
            access,
            values.get("id"),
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
        custom_fields: Mapping[str, Any] | None = None,
        access: FieldAudience | None = None,
    ) -> Branch:
        values = data.model_dump(exclude_unset=True)
        if access is not None:
            branch = await self.get(branch_id)
            values |= await _custom_values(
                self.session,
                "org.branch",
                branch.company_id,
                custom_fields,
                branch.custom_fields,
                access,
                branch_id,
            )
        elif custom_fields:
            raise ValueError("custom_fields requires the caller's access context")
        try:
            return await self.branches.update(branch_id, values, expected_version=expected_version)
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                raise CodeConflict() from exc
            raise

    async def soft_delete(self, branch_id: UUID, *, expected_version: int) -> UUID:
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
        self, *, page: int = 1, page_size: int = 50, company_id: UUID | None = None
    ) -> Page[Warehouse]:
        """Tanpa `company_id`: semua yang terlihat (company aktif & scope membatasi otomatis)."""
        if company_id is not None:
            return await self.warehouses.list_by_company(company_id, page=page, page_size=page_size)
        return await self.warehouses.list(page=page, page_size=page_size)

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
        custom_fields: Mapping[str, Any] | None = None,
        access: FieldAudience | None = None,
    ) -> Warehouse:
        values = data.model_dump()
        self.warehouses.check_create_scope(values)  # scope.denied sebelum cek referensi
        if await self.companies.get(data.company_id) is None:
            raise RecordReferenceInvalid()
        await self._check_branch(data.company_id, data.branch_id)
        values |= await _custom_values(
            self.session,
            "org.warehouse",
            data.company_id,
            custom_fields,
            None,
            access,
            values.get("id"),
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
        custom_fields: Mapping[str, Any] | None = None,
        access: FieldAudience | None = None,
    ) -> Warehouse:
        values = data.model_dump(exclude_unset=True)
        if access is not None:
            current = await self.get(warehouse_id)
            values |= await _custom_values(
                self.session,
                "org.warehouse",
                current.company_id,
                custom_fields,
                current.custom_fields,
                access,
                warehouse_id,
            )
        elif custom_fields:
            raise ValueError("custom_fields requires the caller's access context")
        if "branch_id" in values:
            warehouse = await self.get(warehouse_id)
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
