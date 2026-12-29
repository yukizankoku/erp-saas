"""Repository modul org. Query selalu dari `self.select()` (scope tenant + belum dihapus)."""

from uuid import UUID

import sqlalchemy as sa

from app.core.tenancy.context import require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.list_query import ListParams
from app.framework.repository import DEFAULT_PAGE_SIZE, Page
from app.framework.resource import ResourceRepository
from app.modules.org.models import Branch, Company, Warehouse


class CompanyRepository(ResourceRepository[Company]):
    model = Company
    default_sort = ("-id",)  # urutan lama (framework `list`): id menurun


class _CompanyChildRepository[T: (Branch, Warehouse)](ResourceRepository[T]):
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
        result = await self.search(
            ListParams(page=page, page_size=page_size, q=q),
            frozenset(),
            self.model.company_id == company_id,  # bukan `parents`: None di sini = kosong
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


class WarehouseRepository(_CompanyChildRepository[Warehouse]):
    model = Warehouse

    async def has_any_for_branch(self, branch_id: UUID) -> bool:
        await ensure_tenant_bound(self.session)
        stmt = self._alive().where(Warehouse.branch_id == branch_id).limit(1)
        return (await self.session.scalars(stmt)).first() is not None
