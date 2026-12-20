"""Repository modul org. Query selalu dari `self.select()` (scope tenant + belum dihapus)."""

from uuid import UUID

import sqlalchemy as sa

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.record import BaseRecord
from app.framework.repository import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, Page, TenantRepository
from app.modules.org.models import Branch, Company, Warehouse


def _like_pattern(q: str) -> str:
    """Pola `%q%` dengan `\\`, `%`, `_` di-escape agar dicocokkan literal (ESCAPE `\\`)."""
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class _SearchableRepository[T: BaseRecord](TenantRepository[T]):
    """Daftar terpaginasi + pencarian `q` (ILIKE pada kolom `search_columns`) di atas `select()`."""

    search_columns: tuple[str, ...] = ("code",)
    list_order: tuple[str, ...] = ("code", "id")
    list_order_desc: bool = False

    async def _search_page(
        self,
        *criteria: sa.ColumnElement[bool],
        q: str | None,
        page: int,
        page_size: int,
    ) -> Page[T]:
        if page < 1:
            raise ValueError("page must be >= 1")
        if not 1 <= page_size <= MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(*criteria)
        needle = (q or "").strip()
        if needle:
            pattern = _like_pattern(needle)
            stmt = stmt.where(
                sa.or_(
                    *(
                        getattr(self.model, c).ilike(pattern, escape="\\")
                        for c in self.search_columns
                    )
                )
            )
        order = [getattr(self.model, c) for c in self.list_order]
        if self.list_order_desc:
            order = [c.desc() for c in order]
        stmt = stmt.order_by(*order).offset((page - 1) * page_size).limit(page_size + 1)
        rows = (await self.session.scalars(stmt)).all()
        return Page(
            items=rows[:page_size], page=page, page_size=page_size, has_more=len(rows) > page_size
        )


class CompanyRepository(_SearchableRepository[Company]):
    model = Company
    search_columns = ("code", "legal_name")
    list_order = ("id",)
    list_order_desc = True  # urutan lama (framework `list`): id menurun

    async def search(
        self, *, q: str | None = None, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE
    ) -> Page[Company]:
        return await self._search_page(q=q, page=page, page_size=page_size)


class _CompanyChildRepository[T: (Branch, Warehouse)](_SearchableRepository[T]):
    search_columns = ("code", "name")

    async def list_by_company(
        self,
        company_id: UUID,
        *,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        q: str | None = None,
    ) -> Page[T]:
        return await self._search_page(
            self.model.company_id == company_id, q=q, page=page, page_size=page_size
        )

    async def has_any_for_company(self, company_id: UUID) -> bool:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(self.model.company_id == company_id).limit(1)
        return (await self.session.scalars(stmt)).first() is not None


class BranchRepository(_CompanyChildRepository[Branch]):
    model = Branch

    async def search(
        self,
        *,
        company_id: UUID | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Page[Branch]:
        criteria = [] if company_id is None else [Branch.company_id == company_id]
        return await self._search_page(*criteria, q=q, page=page, page_size=page_size)


class WarehouseRepository(_CompanyChildRepository[Warehouse]):
    model = Warehouse

    async def search(
        self,
        *,
        company_id: UUID | None = None,
        branch_id: UUID | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Page[Warehouse]:
        criteria = []
        if company_id is not None:
            criteria.append(Warehouse.company_id == company_id)
        if branch_id is not None:
            criteria.append(Warehouse.branch_id == branch_id)
        return await self._search_page(*criteria, q=q, page=page, page_size=page_size)

    async def has_any_for_branch(self, branch_id: UUID) -> bool:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(Warehouse.branch_id == branch_id).limit(1)
        return (await self.session.scalars(stmt)).first() is not None
