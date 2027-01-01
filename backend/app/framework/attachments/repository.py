"""Repository lampiran + operasi massal untuk soft delete induk (P1-10 memanggilnya)."""

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import CursorResult

from app.core.config import get_settings
from app.core.ids import uuid7, uuid7_floor
from app.core.tenancy.context import current_user_id, require_tenant_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.attachments.models import (
    STATUS_PENDING,
    STATUS_READY,
    STATUS_REJECTED,
    Attachment,
)
from app.framework.audit.recorder import record_event
from app.framework.plan_quota import prepare_quota_lock
from app.framework.repository import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Page,
    TenantRepository,
)

REASON_DELETED = "deleted"  # dihapus pengguna satu per satu, bukan bersama induknya
# Alasan `rejected` dari penolakan isi oleh `confirm` (#247).
CONTENT_REJECT_REASONS = ("too_large", "size_mismatch", "type_not_allowed")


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

    async def count_deleted(
        self, parent_model: str, parent_id: UUID, *, after: datetime, until: datetime
    ) -> int:
        await ensure_tenant_bound(self.session)
        stmt = sa.select(sa.func.count()).where(
            Attachment.tenant_id == require_tenant_id(),
            Attachment.parent_model == parent_model,
            Attachment.parent_id == parent_id,
            Attachment.reject_reason == REASON_DELETED,
            Attachment.deleted_at > after,
            Attachment.deleted_at <= until,
        )
        return int(await self.session.scalar(stmt) or 0)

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

    async def claim_external_key(self, key: str) -> bool:
        """Tandai tiket unggah `key` terpakai. False bila tiketnya sudah kedaluwarsa (objeknya
        dihapus/akan dihapus GC). Kunci tanpa tiket diterima. `FOR UPDATE`: tahap 1 GC dan
        pemasangan saling menunggu atau melewati."""
        tenant_id = await ensure_tenant_bound(self.session)
        stmt = (
            sa.select(Attachment)
            .where(Attachment.tenant_id == tenant_id, Attachment.external_key == key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        ticket = (await self.session.scalars(stmt)).one_or_none()
        if ticket is None:
            return True
        if ticket.status != STATUS_PENDING:
            return False
        ticket.external_key = None
        await self.session.flush()
        return True

    async def lock_quota(self) -> None:
        """Kunci advisory kuota per tenant sampai akhir transaksi: dua request_upload paralel tak
        sama-sama lolos kuota. Diambil juga untuk paket tanpa batas, agar unggahan yang sedang
        berjalan saat paket diturunkan tetap diserialkan dengan unggahan sesudahnya."""
        tenant_id = await ensure_tenant_bound(self.session)
        await prepare_quota_lock(self.session, "attachment quota")  # RC + lock_timeout 3s (#229)
        await self.session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"attachments-quota:{tenant_id}"},
        )

    async def used_bytes(
        self, *, pending_ttl_seconds: int, upload_url_ttl_seconds: int | None = None
    ) -> int:
        """`usage_bytes` di bawah kunci per tenant (untuk penegakan kuota)."""
        await self.lock_quota()
        return await self.usage_bytes(
            pending_ttl_seconds=pending_ttl_seconds, upload_url_ttl_seconds=upload_url_ttl_seconds
        )

    @staticmethod
    def _reserved(
        pending_ttl_seconds: int, upload_url_ttl_seconds: int | None
    ) -> sa.ColumnElement[bool]:
        """Tiket yang masih memesan kuota: `pending` belum kedaluwarsa, atau ditolak `confirm`
        selagi URL PUT-nya masih berlaku (penolakan bukan pembatalan tiket, #247)."""
        if upload_url_ttl_seconds is None:
            upload_url_ttl_seconds = get_settings().attachment_upload_url_ttl_seconds
        now = datetime.now(UTC)
        return sa.or_(
            sa.and_(
                Attachment.status == STATUS_PENDING,
                Attachment.created_at > now - timedelta(seconds=pending_ttl_seconds),
            ),
            sa.and_(
                Attachment.status == STATUS_REJECTED,
                Attachment.reject_reason.in_(CONTENT_REJECT_REASONS),
                Attachment.created_at > now - timedelta(seconds=upload_url_ttl_seconds),
            ),
        )

    @staticmethod
    def _quota_select(*columns: sa.ColumnElement[Any]) -> sa.Select[Any]:
        """Baris tenant untuk hitungan kuota, TERMASUK yang terhapus: `pending` yang ikut terhapus
        bersama induknya tetap memesan kuota sampai TTL/GC (#229) — tanpa ini, hapus induk lalu
        minta unggah lagi memberi URL unggah baru di luar batas paket/per pengguna."""
        return sa.select(*columns).where(Attachment.tenant_id == require_tenant_id())

    async def usage_bytes(
        self, *, pending_ttl_seconds: int, upload_url_ttl_seconds: int | None = None
    ) -> int:
        """Pemakaian: `ready` aktif + tiket yang masih memesan (`_reserved`), terhapus atau tidak
        (tanpa kunci; baca saja)."""
        await ensure_tenant_bound(self.session)
        stmt = self._quota_select(sa.func.coalesce(sa.func.sum(Attachment.size_bytes), 0)).where(
            sa.or_(
                sa.and_(Attachment.status == STATUS_READY, Attachment.deleted_at.is_(None)),
                self._reserved(pending_ttl_seconds, upload_url_ttl_seconds),
            )
        )
        return int((await self.session.execute(stmt)).scalar_one())

    async def pending_of(
        self,
        user_id: UUID,
        *,
        pending_ttl_seconds: int,
        upload_url_ttl_seconds: int | None = None,
    ) -> tuple[int, int]:
        """(jumlah, byte) tiket yang masih memesan milik satu pengunggah, terhapus atau tidak.

        Panggil di bawah `lock_quota`."""
        await ensure_tenant_bound(self.session)
        stmt = self._quota_select(
            sa.func.count(), sa.func.coalesce(sa.func.sum(Attachment.size_bytes), 0)
        ).where(
            Attachment.uploaded_by == user_id,
            self._reserved(pending_ttl_seconds, upload_url_ttl_seconds),
        )
        count, total = (await self.session.execute(stmt)).one()
        return int(count), int(total)

    async def recent_requests(self, user_id: UUID, window: timedelta) -> int:
        """Tiket yang diminta pengguna dalam `window` terakhir, status apa pun (juga terhapus).

        Baris penjadwalan GC (logo/induk di-purge) bukan tiket: kuncinya tak memuat id barisnya."""
        await ensure_tenant_bound(self.session)
        # Batas id memakai indeks PK, bukan pemindaian tabel di bawah kunci tenant; longgar satu
        # menit untuk selisih jam aplikasi dan DB, `created_at` yang menentukan.
        floor = uuid7_floor(datetime.now(UTC) - window - timedelta(minutes=1))
        stmt = self._quota_select(sa.func.count()).where(
            Attachment.id > floor,
            Attachment.uploaded_by == user_id,
            Attachment.created_at > sa.func.now() - window,
            sa.func.strpos(Attachment.storage_key, sa.cast(Attachment.id, sa.Text)) > 0,
        )
        return int((await self.session.execute(stmt)).scalar_one())

    async def soft_delete_for_parent(
        self, parent_model: str, parent_id: UUID, *, batch_id: UUID | None = None
    ) -> UUID:
        """Soft delete semua lampiran aktif induk; `delete_batch_id` = batch induk (restore)."""
        await ensure_tenant_bound(self.session)
        batch = batch_id or uuid7()
        result = await self.session.execute(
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
        await self._audit_bulk("delete", parent_model, parent_id, batch, result)
        return batch

    async def _audit_bulk(
        self, action: str, parent_model: str, parent_id: UUID, batch_id: UUID, result: Any
    ) -> None:
        """UPDATE massal melewati listener audit: satu baris ringkasan, bukan satu per berkas."""
        if (count := cast(CursorResult[Any], result).rowcount) > 0:
            details = {
                "parent_model": parent_model,
                "parent_id": parent_id,
                "batch_id": batch_id,
                "count": count,
            }
            await record_event(self.session, action, entity_type="attachments", details=details)

    async def restorable_bytes(self, parent_model: str, parent_id: UUID, batch_id: UUID) -> int:
        """Byte `ready` terhapus yang akan dihitung lagi bila batch induk ini dipulihkan."""
        await ensure_tenant_bound(self.session)
        stmt = sa.select(sa.func.coalesce(sa.func.sum(Attachment.size_bytes), 0)).where(
            *self._parent_clause(parent_model, parent_id),
            Attachment.delete_batch_id == batch_id,
            Attachment.status == STATUS_READY,
        )
        return int((await self.session.execute(stmt)).scalar_one())

    async def restore_for_parent(self, parent_model: str, parent_id: UUID, batch_id: UUID) -> None:
        """Pulihkan hanya lampiran `ready` yang ikut terhapus dalam batch induk tersebut.

        Unggahan `pending` tidak dihidupkan lagi (#229): pesanan kuotanya akan lolos tanpa cek batas
        paket/per pengguna. Baris itu tetap terhapus dan GC tetap mengakhirinya (TTL → `rejected`),
        dan yang sudah `rejected` juga tidak dihidupkan.
        """
        await ensure_tenant_bound(self.session)
        result = await self.session.execute(
            sa.update(Attachment)
            .where(
                *self._parent_clause(parent_model, parent_id),
                Attachment.delete_batch_id == batch_id,
                Attachment.status == STATUS_READY,
            )
            .values(
                deleted_at=None,
                deleted_by=None,
                delete_batch_id=None,
                version=Attachment.version + 1,
            )
            .execution_options(synchronize_session="fetch")
        )
        await self._audit_bulk("restore", parent_model, parent_id, batch_id, result)

    async def purge_for_parent(
        self, parent_model: str | None, parent_id: UUID, storage_keys: tuple[str, ...] = ()
    ) -> list[str]:
        """Purge induk (Recycle Bin, #125): tandai SEMUA lampiran induk `rejected` (alasan
        `parent_purged`, tetap soft-deleted) agar GC (`gc.py`) menghapus objeknya setelah commit;
        `storage_keys` (mis. `companies.logo_key`) dijadwalkan lewat baris `rejected` baru.

        Mengembalikan `parent_model` asing yang ditemukan: kosong = aman. `parent_model` None atau
        tak cocok dengan lampiran yang ada → tak ada yang diubah; pemanggil WAJIB menolak purge
        (fail-closed). Tanpa DELETE baris (`app_runtime` tak punya hak itu); tanpa I/O storage.
        """
        tenant_id = await ensure_tenant_bound(self.session)
        rows = (
            await self.session.scalars(
                sa.select(Attachment)
                .where(Attachment.tenant_id == tenant_id, Attachment.parent_id == parent_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
        foreign = sorted({r.parent_model for r in rows if r.parent_model != parent_model})
        if foreign:
            return foreign
        now = datetime.now(UTC)
        for row in rows:
            row.status = STATUS_REJECTED
            row.reject_reason = "parent_purged"
            # UU PDP: metadata pribadi dikosongkan; baris tinggal jejak teknis untuk GC objek.
            row.filename = "purged"
            row.sha256 = None
            row.content_type = None
            if row.deleted_at is None:
                row.deleted_at = now
                row.deleted_by = current_user_id()
        if storage_keys:
            if parent_model is None:
                raise ValueError("parent_model required to schedule storage keys")
            self._add_gc_rows(
                tenant_id, parent_model, parent_id, storage_keys, "parent_purged", now
            )
        await self.session.flush()
        return []

    async def schedule_storage_keys(
        self, parent_model: str, parent_id: UUID, storage_keys: tuple[str, ...], *, reason: str
    ) -> None:
        """Jadwalkan objek storage luar skema lampiran (mis. logo lama yang diganti, #157) ke GC
        lewat baris `rejected` soft-deleted. Pemanggil WAJIB sudah memvalidasi prefiks & bahwa
        kunci tak dirujuk lagi. Tanpa I/O storage; objek dihapus GC setelah commit."""
        tenant_id = await ensure_tenant_bound(self.session)
        self._add_gc_rows(
            tenant_id, parent_model, parent_id, storage_keys, reason, datetime.now(UTC)
        )
        await self.session.flush()

    def _add_gc_rows(
        self,
        tenant_id: UUID,
        parent_model: str,
        parent_id: UUID,
        storage_keys: tuple[str, ...],
        reason: str,
        now: datetime,
    ) -> None:
        for key in storage_keys:
            self.session.add(
                Attachment(
                    tenant_id=tenant_id,
                    parent_model=parent_model,
                    parent_id=parent_id,
                    storage_key=key,
                    filename="purged",
                    size_bytes=1,
                    uploaded_by=current_user_id() or UUID(int=0),
                    status=STATUS_REJECTED,
                    reject_reason=reason,
                    deleted_at=now,
                    deleted_by=current_user_id(),
                )
            )

    async def key_scheduled_for_gc(self, key: str) -> bool:
        """Apakah `key` tercatat di baris `rejected` (objeknya dihapus/akan dihapus GC)."""
        tenant_id = await ensure_tenant_bound(self.session)
        stmt = (
            sa.select(Attachment.id)
            .where(
                Attachment.tenant_id == tenant_id,
                Attachment.storage_key == key,
                Attachment.status == STATUS_REJECTED,
            )
            .limit(1)
        )
        return (await self.session.scalar(stmt)) is not None

    async def key_in_use(self, key: str, *, exclude_parent: UUID) -> bool:
        """Apakah `key` dirujuk lampiran hidup (belum dihapus/ditolak) milik induk lain."""
        tenant_id = await ensure_tenant_bound(self.session)
        stmt = (
            sa.select(Attachment.id)
            .where(
                Attachment.tenant_id == tenant_id,
                Attachment.storage_key == key,
                Attachment.parent_id != exclude_parent,
                Attachment.deleted_at.is_(None),
                Attachment.status != STATUS_REJECTED,
            )
            .limit(1)
        )
        return (await self.session.scalar(stmt)) is not None

    @staticmethod
    def _parent_clause(parent_model: str, parent_id: UUID) -> tuple[sa.ColumnElement[bool], ...]:
        return (
            Attachment.tenant_id == require_tenant_id(),
            Attachment.parent_model == parent_model,
            Attachment.parent_id == parent_id,
        )
