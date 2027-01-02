"""Repository notifikasi. SEMUA akses data wajib lewat `user_id` pemilik (ADR 0017 §3).

Tidak ada metode tanpa `user_id`: notifikasi user lain (di tenant sama maupun lain) = tidak ada
(`None` -> 404). Tenant tetap di-scope oleh `TenantRepository` + RLS.
"""

from collections.abc import Collection, Mapping
from typing import Any, NoReturn
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.repository import TenantRepository
from app.modules.notifications.models import (
    Notification,
    NotificationPreference,
    NotificationSettings,
)


def _blocked(name: str) -> NoReturn:
    raise NotImplementedError(
        f"{name}() is disabled: notification data must be accessed per owner (user_id)"
    )


class _OwnerOnly:
    """Mematikan metode generik `TenantRepository` yang tidak mengenal `user_id`."""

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


class _NoCreate(_OwnerOnly):
    async def create(self, values: Mapping[str, Any], **_: Any) -> NoReturn:
        _blocked("create")


class NotificationRepository(_NoCreate, TenantRepository[Notification]):
    model = Notification

    async def get_owned(self, user_id: UUID, notification_id: UUID) -> Notification | None:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(
            Notification.user_id == user_id, Notification.id == notification_id
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_owned(
        self, user_id: UUID, *, limit: int, cursor: UUID | None, unread_only: bool
    ) -> list[Notification]:
        """Terbaru dulu (id UUIDv7 menurun); `cursor` = id terakhir halaman sebelumnya.

        Mengembalikan hingga `limit + 1` baris (baris ekstra = ada halaman berikutnya).
        """
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(Notification.user_id == user_id)
        if unread_only:
            stmt = stmt.where(Notification.read_at.is_(None))
        if cursor is not None:
            stmt = stmt.where(Notification.id < cursor)
        stmt = stmt.order_by(Notification.id.desc()).limit(limit + 1)
        return list((await self.session.scalars(stmt)).all())

    async def count_unread(self, user_id: UUID) -> int:
        await ensure_tenant_bound(self.session)
        stmt = sa.select(sa.func.count()).select_from(
            self.select()
            .where(Notification.user_id == user_id, Notification.read_at.is_(None))
            .subquery()
        )
        return int(await self.session.scalar(stmt) or 0)

    async def mark_all_read(self, user_id: UUID) -> int:
        """Satu UPDATE atas belum-dibaca milik `user_id`; kembalikan jumlah baris (rowcount)."""
        tenant_id = await ensure_tenant_bound(self.session)
        result = await self.session.execute(
            sa.update(Notification)
            .where(
                Notification.tenant_id == tenant_id,
                Notification.user_id == user_id,
                Notification.read_at.is_(None),
                Notification.deleted_at.is_(None),
            )
            .values(
                read_at=sa.func.now(), updated_at=sa.func.now(), version=Notification.version + 1
            )
            .execution_options(synchronize_session="fetch")
        )
        return int(getattr(result, "rowcount", 0) or 0)


async def lock_preferences(session: AsyncSession, user_id: UUID) -> None:
    """Serialkan perubahan preferensi dan jam tenang satu user sampai transaksi selesai. Tanpa ini
    dua penyimpanan pertama yang bersamaan sama-sama INSERT, dan yang kedua gagal."""
    tenant_id = await ensure_tenant_bound(session)
    await session.execute(
        sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"notification-preferences:{tenant_id}:{user_id}"},
    )


class PreferenceRepository(_OwnerOnly, TenantRepository[NotificationPreference]):
    model = NotificationPreference

    async def for_users(
        self, user_ids: Collection[UUID], event_type: str | None = None
    ) -> list[NotificationPreference]:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(NotificationPreference.user_id.in_(list(user_ids)))
        if event_type is not None:
            stmt = stmt.where(NotificationPreference.event_type == event_type)
        return list((await self.session.scalars(stmt)).all())


class SettingsRepository(_OwnerOnly, TenantRepository[NotificationSettings]):
    model = NotificationSettings

    async def for_users(self, user_ids: Collection[UUID]) -> dict[UUID, NotificationSettings]:
        await ensure_tenant_bound(self.session)
        stmt = self.select().where(NotificationSettings.user_id.in_(list(user_ids)))
        return {s.user_id: s for s in (await self.session.scalars(stmt)).all()}
