"""Repository saved view. SEMUA akses data wajib lewat `user_id` pemilik.

View user lain (di tenant sama maupun lain) = tidak ada (`None` -> 404). Tenant di-scope oleh
`TenantRepository` + RLS; RLS tidak membedakan user, jadi filter `user_id` di sinilah penjaganya.
"""

from collections.abc import Mapping
from typing import Any, NoReturn
from uuid import UUID

import sqlalchemy as sa

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.repository import TenantRepository
from app.modules.views.models import SavedView

ViewRows = list[SavedView]  # di dalam class, `list` = metode yang diblokir


def _blocked(name: str) -> NoReturn:
    raise NotImplementedError(f"{name}() is disabled: saved views are accessed per owner (user_id)")


class SavedViewRepository(TenantRepository[SavedView]):
    model = SavedView

    async def get(self, id: UUID) -> NoReturn:
        _blocked("get")

    async def list(self, *, page: int = 1, page_size: int = 50) -> NoReturn:
        _blocked("list")

    async def update(
        self, id: UUID, values: Mapping[str, Any], *, expected_version: int, **_: Any
    ) -> NoReturn:
        _blocked("update")

    async def soft_delete(
        self, id: UUID, *, expected_version: int, batch_id: UUID | None = None
    ) -> NoReturn:
        _blocked("soft_delete")

    async def lock(self, user_id: UUID, model_key: str) -> None:
        """Serialkan tulis per (tenant, user, model) sampai transaksi selesai (batas, nama,
        default tunggal)."""
        tenant_id = await ensure_tenant_bound(self.session)
        await self.session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"saved-views:{tenant_id}:{user_id}:{model_key}"},
        )

    async def get_owned(self, user_id: UUID, view_id: UUID) -> SavedView | None:
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(SavedView.user_id == user_id, SavedView.id == view_id)
            .execution_options(populate_existing=True)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_owned(self, user_id: UUID, model_key: str) -> ViewRows:
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(SavedView.user_id == user_id, SavedView.model_key == model_key)
            .order_by(sa.func.lower(SavedView.name), SavedView.id)
        )
        return [*(await self.session.scalars(stmt)).all()]

    async def count_owned(self, user_id: UUID, model_key: str) -> int:
        await ensure_tenant_bound(self.session)
        stmt = sa.select(sa.func.count()).select_from(
            self.select()
            .where(SavedView.user_id == user_id, SavedView.model_key == model_key)
            .subquery()
        )
        return int(await self.session.scalar(stmt) or 0)

    async def name_taken(
        self, user_id: UUID, model_key: str, name: str, *, exclude: UUID | None = None
    ) -> bool:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(
            SavedView.user_id == user_id,
            SavedView.model_key == model_key,
            sa.func.lower(SavedView.name) == sa.func.lower(name),
        )
        if exclude is not None:
            stmt = stmt.where(SavedView.id != exclude)
        return (await self.session.scalars(stmt.limit(1))).first() is not None

    async def clear_default(self, user_id: UUID, model_key: str) -> None:
        """Lewat ORM agar `version` view lama ikut naik; flush sebelum default baru dipasang
        (unique parsial tidak deferrable)."""
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(
            SavedView.user_id == user_id,
            SavedView.model_key == model_key,
            SavedView.is_default.is_(True),
        )
        for row in (await self.session.scalars(stmt)).all():
            row.is_default = False
        await self.session.flush()
