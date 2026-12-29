"""Repository modul org. Query selalu dari `self.select()` (scope tenant + belum dihapus)."""

from uuid import UUID

from app.framework.list_query import ListParams
from app.framework.repository import DEFAULT_PAGE_SIZE, Page
from app.framework.resource import ResourceRepository
from app.modules.org.models import Branch, Company, Warehouse


class CompanyRepository(ResourceRepository[Company]):
    model = Company
    default_sort = ("-id",)  # urutan lama (framework `list`): id menurun


class _CompanyChildRepository[T: (Branch, Warehouse)](ResourceRepository[T]):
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


class BranchRepository(_CompanyChildRepository[Branch]):
    model = Branch


class WarehouseRepository(_CompanyChildRepository[Warehouse]):
    model = Warehouse
