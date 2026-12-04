"""Repository lampiran + operasi massal untuk soft delete induk (P1-10 memanggilnya)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import sqlalchemy as sa

from app.core.ids import uuid7
from app.core.tenancy.context import current_user_id, require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.attachments.models import STATUS_PENDING, STATUS_READY, Attachment
from app.framework.repository import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Page,
    TenantRepository,
)


class AttachmentRepository(TenantRepository[Attachment]):
    model = Attachment

    async def list_for_parent(
        self,
        parent_model: str,
        parent_id: UUID,
        *,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Page[Attachment]:
        """Hanya lampiran `ready` & belum dihapus (pending/rejected tak pernah terlihat klien)."""
        if page < 1 or not 1 <= page_size <= MAX_PAGE_SIZE:
            raise ValueError("invalid pagination")
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(
                Attachment.parent_model == parent_model,
                Attachment.parent_id == parent_id,
                Attachment.status == STATUS_READY,
            )
            .order_by(Attachment.id)
            .offset((page - 1) * page_size)
            .limit(page_size + 1)
        )
        rows = (await self.session.scalars(stmt)).all()
        return Page(
            items=rows[:page_size], page=page, page_size=page_size, has_more=len(rows) > page_size
        )

    async def get_for_update(self, attachment_id: UUID) -> Attachment | None:
        """Seperti `get` + `FOR UPDATE`: konfirmasi paralel atas baris yang sama diserialkan."""
        await ensure_tenant_bound(self.session)
        stmt = (
            self.select()
            .where(Attachment.id == attachment_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def used_bytes(self, *, pending_ttl_seconds: int) -> int:
        """Kuota terpakai: `ready` aktif + `pending` yang belum kedaluwarsa. Serial per tenant."""
        tenant_id = await ensure_tenant_bound(self.session)
        # Kunci advisory per tenant sampai akhir transaksi: dua request_upload paralel tak
        # sama-sama lolos kuota.
        await self.session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"attachments-quota:{tenant_id}"},
        )
        cutoff = datetime.now(UTC) - timedelta(seconds=pending_ttl_seconds)
        stmt = (
            self.select()
            .with_only_columns(sa.func.coalesce(sa.func.sum(Attachment.size_bytes), 0))
            .where(
                sa.or_(
                    Attachment.status == STATUS_READY,
                    sa.and_(Attachment.status == STATUS_PENDING, Attachment.created_at > cutoff),
                )
            )
        )
        return int((await self.session.execute(stmt)).scalar_one())

    async def soft_delete_for_parent(
        self, parent_model: str, parent_id: UUID, *, batch_id: UUID | None = None
    ) -> UUID:
        """Soft delete semua lampiran aktif induk; `delete_batch_id` = batch induk (restore)."""
        await ensure_tenant_bound(self.session)
        batch = batch_id or uuid7()
        await self.session.execute(
            sa.update(Attachment)
            .where(*self._parent_clause(parent_model, parent_id), Attachment.deleted_at.is_(None))
            .values(
                deleted_at=datetime.now(UTC),
                deleted_by=current_user_id(),
                delete_batch_id=batch,
                version=Attachment.version + 1,
            )
            .execution_options(synchronize_session="fetch")
        )
        return batch

    async def restore_for_parent(self, parent_model: str, parent_id: UUID, batch_id: UUID) -> None:
        """Pulihkan hanya lampiran yang ikut terhapus dalam batch induk tersebut."""
        await ensure_tenant_bound(self.session)
        await self.session.execute(
            sa.update(Attachment)
            .where(
                *self._parent_clause(parent_model, parent_id),
                Attachment.delete_batch_id == batch_id,
            )
            .values(
                deleted_at=None,
                deleted_by=None,
                delete_batch_id=None,
                version=Attachment.version + 1,
            )
            .execution_options(synchronize_session="fetch")
        )

    @staticmethod
    def _parent_clause(parent_model: str, parent_id: UUID) -> tuple[sa.ColumnElement[bool], ...]:
        return (
            Attachment.tenant_id == require_tenant_id(),
            Attachment.parent_model == parent_model,
            Attachment.parent_id == parent_id,
        )
