"""Repository modul org. Query selalu dari `self.select()` (scope tenant + belum dihapus)."""

from uuid import UUID

import sqlalchemy as sa

from app.core.tenancy.context import require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.list_query import ListParams, ListResult, apply_list_query
from app.framework.record import BaseRecord
from app.framework.repository import DEFAULT_PAGE_SIZE, Page, TenantRepository
from app.modules.org.models import Branch, Company, Warehouse


class _ListRepository[T: BaseRecord](TenantRepository[T]):
    """Daftar via grammar list standar (`framework.list_query`) di atas `select()`."""

    default_sort: tuple[str, ...] = ("code", "id")

    async def list_grammar(
        self,
        params: ListParams,
        permissions: frozenset[str],
        *criteria: sa.ColumnElement[bool],
    ) -> ListResult[T]:
        await ensure_tenant_bound(self.session)
        ui = self.model.__ui__  # type: ignore[attr-defined]
        query = apply_list_query(
            self.select().where(*criteria),
            ui,
            params,
            permissions=permissions,
            default_sort=self.default_sort,
            model=self.model,
        )
        return await query.execute(self.session)


class CompanyRepository(_ListRepository[Company]):
    model = Company
    default_sort = ("-id",)  # urutan lama (framework `list`): id menurun


class _CompanyChildRepository[T: (Branch, Warehouse)](_ListRepository[T]):
    def _alive(self) -> sa.Select[T]:
        """Baris aktif tenant TANPA filter company aktif/scope: cek "masih punya anak" (hapus induk)
        wajib melihat semua anak, termasuk yang di luar `X-Company-Id` atau scope pemanggil."""
        return sa.select(self.model).where(
            self.model.tenant_id == require_tenant_id(), self.model.deleted_at.is_(None)
        )

    async def list_by_company(
        self,
        company_id: UUID,
        *,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        q: str | None = None,
    ) -> Page[T]:
        result = await self.list_grammar(
            ListParams(page=page, page_size=page_size, q=q),
            frozenset(),
            self.model.company_id == company_id,
        )
        return Page(
            items=result.items,
            page=result.page,
            page_size=result.page_size,
            has_more=result.has_more,
        )

    async def has_any_for_company(self, company_id: UUID) -> bool:
        await ensure_tenant_bound(self.session)
        stmt = self._alive().where(self.model.company_id == company_id).limit(1)
        return (await self.session.scalars(stmt)).first() is not None


class BranchRepository(_CompanyChildRepository[Branch]):
    model = Branch

    async def search(
        self,
        params: ListParams,
        permissions: frozenset[str],
        *extra: sa.ColumnElement[bool],
        company_id: UUID | None = None,
    ) -> ListResult[Branch]:
        criteria = [*extra] if company_id is None else [*extra, Branch.company_id == company_id]
        return await self.list_grammar(params, permissions, *criteria)


class WarehouseRepository(_CompanyChildRepository[Warehouse]):
    model = Warehouse

    async def search(
        self,
        params: ListParams,
        permissions: frozenset[str],
        *extra: sa.ColumnElement[bool],
        company_id: UUID | None = None,
        branch_id: UUID | None = None,
    ) -> ListResult[Warehouse]:
        criteria = [*extra]
        if company_id is not None:
            criteria.append(Warehouse.company_id == company_id)
        if branch_id is not None:
            criteria.append(Warehouse.branch_id == branch_id)
        return await self.list_grammar(params, permissions, *criteria)

    async def has_any_for_branch(self, branch_id: UUID) -> bool:
        await ensure_tenant_bound(self.session)
        stmt = self._alive().where(Warehouse.branch_id == branch_id).limit(1)
        return (await self.session.scalars(stmt)).first() is not None
