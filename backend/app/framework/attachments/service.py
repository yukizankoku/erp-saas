"""Service lampiran (CORE-ATT-01..04): upload bertahap, deteksi tipe, kuota, unduh aman.

Kuota tenant = `attachment_bytes` paket efektif (port `Entitlements`, ADR 0020 §2/§6); terlampaui →
409 `plan.limit_exceeded` (`key="attachment_bytes"`). `None` = tanpa batas.

Alur: `request_upload` (cek induk + batas + kuota → baris `pending` + signed PUT) → klien PUT
langsung ke storage → `confirm_upload` (`stat` ukuran dulu, baru baca objek, deteksi magic bytes,
sha256 → `ready`, isi disalin ke kunci final tanpa URL PUT; gagal → objek dihapus + `rejected`) →
`download_url` (signed GET, selalu attachment). Pratinjau memakai URL yang sama: klien membacanya
sebagai data dan memilih tipe tampilan dari `content_type` hasil deteksi server (#319).

Service tidak commit, kecuali penolakan di `confirm_upload`: status `rejected` di-commit sebelum
error dilempar (rollback pemanggil akan membatalkannya, sedangkan objek sudah terhapus).
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.ids import uuid7
from app.core.plans.service import EntitlementService
from app.core.ports.entitlements import Entitlements
from app.core.ports.storage import ObjectStorage, PresignedUrl, assert_tenant_owned, tenant_key
from app.core.tenancy.context import current_user_id
from app.framework.approval import APPROVED, file_parent, note_file_editors
from app.framework.attachments.access import (
    Action,
    Caller,
    ParentAccessRegistry,
    parent_access,
    parent_class,
)
from app.framework.attachments.errors import (
    AttachmentRejected,
    FileTooLarge,
    NotPending,
    ParentApproved,
    ParentForbidden,
    PendingLimitExceeded,
    TypeNotAllowed,
    UploadRateLimited,
)
from app.framework.attachments.filetype import (
    ALLOWED_TYPES,
    content_disposition,
    detect_content_type,
    sanitize_filename,
)
from app.framework.attachments.models import (
    STATUS_PENDING,
    STATUS_READY,
    STATUS_REJECTED,
    Attachment,
)
from app.framework.attachments.repository import REASON_DELETED, AttachmentRepository
from app.framework.audit.recorder import record_event
from app.framework.errors import (
    PermissionDenied,
    PlanLimitExceeded,
    RecordNotFound,
    RecordPostedLocked,
    ScopeDenied,
)
from app.framework.recycle import can_be_posted, is_posted
from app.framework.repository import Page

logger = logging.getLogger(__name__)

# Klien selalu mengunggah sebagai biner opak; tipe sebenarnya ditentukan server saat konfirmasi.
UPLOAD_CONTENT_TYPE = "application/octet-stream"
RATE_WINDOW = timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class UploadTicket:
    attachment: Attachment
    upload: PresignedUrl


@dataclass(frozen=True, slots=True)
class DownloadLink:
    url: PresignedUrl
    filename: str


class AttachmentService:
    def __init__(
        self,
        session: AsyncSession,
        storage: ObjectStorage,
        settings: Settings,
        caller: Caller,
        registry: ParentAccessRegistry = parent_access,
        *,
        entitlements: Entitlements | None = None,
    ) -> None:
        self.session = session
        self.storage = storage
        self.settings = settings
        self.caller = caller
        self.registry = registry
        self.attachments = AttachmentRepository(session)
        self.entitlements = entitlements or EntitlementService(session)

    async def request_upload(
        self, parent_model: str, parent_id: UUID, filename: str, size_bytes: int
    ) -> UploadTicket:
        user_id = current_user_id()
        if user_id is None:
            raise ParentForbidden()
        await self.registry.check(self.session, parent_model, parent_id, "write", self.caller)
        if size_bytes <= 0 or size_bytes > self.settings.attachment_max_bytes:
            raise FileTooLarge()
        await _check_upload_limits(
            self.attachments, self.entitlements, self.settings, user_id, size_bytes
        )
        attachment_id = uuid7()
        # Kunci unggahan sementara; setelah lolos validasi isi disalin ke kunci final yang tak
        # pernah punya URL PUT (signed PUT masih valid s.d. TTL → bisa menimpa objek).
        key = upload_key(attachment_id)
        attachment = await self.attachments.create(
            {
                "id": attachment_id,
                "parent_model": parent_model,
                "parent_id": parent_id,
                "storage_key": key,
                "filename": sanitize_filename(filename),
                "size_bytes": size_bytes,
                "uploaded_by": user_id,
                "status": STATUS_PENDING,
            }
        )
        upload = await self.storage.presigned_upload_url(
            key,
            UPLOAD_CONTENT_TYPE,
            size_bytes,  # URL hanya valid untuk ukuran yang dideklarasikan
            self.settings.attachment_upload_url_ttl_seconds,
        )
        return UploadTicket(attachment, upload)

    async def confirm_upload(self, attachment_id: UUID) -> Attachment:
        # Izin induk dicek SEBELUM `FOR UPDATE`/status: pemanggil tanpa izin tak membedakan
        # lampiran ada (pending/ready/rejected) dari tak ada → 404 seragam.
        visible = await self._get(attachment_id)
        await self._check_parent(visible, "write")
        attachment = await self.attachments.get_for_update(attachment_id)  # serial per baris
        if attachment is None:
            raise RecordNotFound()
        if attachment.status == STATUS_READY:
            return attachment  # idempoten
        if attachment.status == STATUS_REJECTED:
            raise AttachmentRejected()
        age = datetime.now(UTC) - attachment.created_at
        if age > timedelta(seconds=self.settings.attachment_pending_ttl_seconds):
            await self._reject(attachment, "expired")
            raise NotPending()
        # `stat` (HEAD) menolak objek raksasa/salah ukuran SEBELUM diunduh penuh.
        stat = await self.storage.stat(attachment.storage_key)
        if stat is None:
            raise NotPending()
        if stat.size > self.settings.attachment_max_bytes:
            await self._reject(attachment, "too_large")
            raise FileTooLarge()
        if stat.size != attachment.size_bytes:
            await self._reject(attachment, "size_mismatch")
            raise AttachmentRejected()
        try:
            data = await self.storage.get(attachment.storage_key)
        except FileNotFoundError:
            raise NotPending() from None
        if len(data) > self.settings.attachment_max_bytes:
            await self._reject(attachment, "too_large")
            raise FileTooLarge()
        if len(data) != attachment.size_bytes:
            await self._reject(attachment, "size_mismatch")
            raise AttachmentRejected()
        content_type = detect_content_type(data)
        if content_type is None or content_type not in ALLOWED_TYPES:
            await self._reject(attachment, "type_not_allowed")
            raise TypeNotAllowed()
        # Byte yang tervalidasi ditulis ke kunci final (immutable bagi klien); kunci unggahan
        # dihapus. Re-PUT lewat URL unggahan yang belum kedaluwarsa tak menyentuh objek final.
        target_key = final_key(attachment.id)
        await self.storage.put(target_key, data, content_type)
        await self.storage.delete(attachment.storage_key)
        attachment.storage_key = target_key
        attachment.content_type = content_type
        attachment.sha256 = hashlib.sha256(data).hexdigest()
        attachment.status = STATUS_READY
        attachment.confirmed_at = datetime.now(UTC)
        await self.session.flush()
        # Isi berkas milik pemegang tiket, tetapi yang mengonfirmasi yang membuatnya tampil.
        await note_file_editors(
            self.session,
            attachment.parent_model,
            attachment.parent_id,
            (attachment.uploaded_by, current_user_id()),
        )
        return attachment

    async def delete(self, attachment_id: UUID) -> str:
        """Hapus satu berkas; kembalikan kunci objeknya untuk `discard` setelah commit.

        Ditolak selama induknya menunggu persetujuan (pemeriksa induk), sudah disetujui, atau
        sudah diposting. Tidak bisa dipulihkan: barisnya `rejected`, jadi restore induk
        melewatinya. Metadata tetap di baris sampai induknya di-purge."""
        visible = await self._get(attachment_id)
        await self._check_parent(visible, "write")
        attachment = await self.attachments.get_for_update(attachment_id)
        if attachment is None or attachment.status != STATUS_READY:
            raise RecordNotFound()  # sama dengan daftar: hanya berkas `ready` yang terlihat
        if await self._parent_posted(attachment):
            raise RecordPostedLocked()
        parent = await file_parent(self.session, attachment.parent_model, attachment.parent_id)
        if parent is not None and parent.status == APPROVED:
            raise ParentApproved()
        attachment.status = STATUS_REJECTED
        attachment.reject_reason = REASON_DELETED
        attachment.deleted_at = datetime.now(UTC)
        attachment.deleted_by = current_user_id()
        await self.session.flush()
        if parent is not None:
            await note_file_editors(
                self.session, attachment.parent_model, attachment.parent_id, (current_user_id(),)
            )
            # Terlihat di riwayat dokumennya, supaya penyetuju tahu ada berkas yang hilang.
            await record_event(
                self.session,
                "update",
                entity_type=parent.table,
                entity_id=attachment.parent_id,
                company_id=parent.company_id,
                changes={"attachment": "deleted"},
            )
        return attachment.storage_key

    async def discard(self, storage_key: str) -> None:
        """Hapus objek berkas yang penghapusannya sudah di-commit; yang gagal diulang GC."""
        try:
            await self.storage.delete(storage_key)
        except Exception:
            logger.warning("attachment delete: object left for gc", exc_info=True)

    async def download_url(self, attachment_id: UUID) -> DownloadLink:
        attachment = await self._get(attachment_id)
        await self._check_parent(attachment, "read")
        if attachment.status != STATUS_READY:
            raise RecordNotFound()
        # Disposition `attachment` SELALU + tipe opak + nosniff: tak ada rendering inline,
        # sekalipun isi lolos deteksi (HTML/SVG tak pernah lolos; ini sabuk pengaman kedua).
        url = await self.storage.presigned_download_url(
            attachment.storage_key,
            self.settings.attachment_download_url_ttl_seconds,
            response_headers={
                "Content-Disposition": content_disposition(attachment.filename),
                "Content-Type": "application/octet-stream",
                "X-Content-Type-Options": "nosniff",
            },
        )
        return DownloadLink(url, attachment.filename)

    async def list_for_parent(
        self, parent_model: str, parent_id: UUID, *, page: int = 1, page_size: int = 50
    ) -> Page[Attachment]:
        await self.registry.check(self.session, parent_model, parent_id, "read", self.caller)
        return await self.attachments.list_for_parent(
            parent_model, parent_id, page=page, page_size=page_size
        )

    async def _get(self, attachment_id: UUID) -> Attachment:
        attachment = await self.attachments.get(attachment_id)
        if attachment is None:  # tak ada / tenant lain / induknya soft-deleted → sama
            raise RecordNotFound()
        return attachment

    async def _check_parent(self, attachment: Attachment, action: Action) -> None:
        """Cek induk dari `attachment_id`: tanpa izin induk = 404 (sama dengan tak ada)."""
        try:
            await self.registry.check(
                self.session, attachment.parent_model, attachment.parent_id, action, self.caller
            )
        except (PermissionDenied, ParentForbidden, ScopeDenied):
            raise RecordNotFound() from None

    async def _parent_posted(self, attachment: Attachment) -> bool:
        """Panggil setelah pemeriksa induk "write": dokumennya sudah terkunci."""
        model = parent_class(attachment.parent_model)
        if model is None or not can_be_posted(model):
            return False
        query = sa.select(model).where(model.id == attachment.parent_id)
        found = await self.session.scalars(query.execution_options(populate_existing=True))
        return is_posted(found.one())

    async def _reject(self, attachment: Attachment, reason: str) -> None:
        await self.storage.delete(attachment.storage_key)
        attachment.status = STATUS_REJECTED
        attachment.reject_reason = reason
        await self.session.commit()


async def _check_upload_limits(
    attachments: AttachmentRepository,
    entitlements: Entitlements,
    settings: Settings,
    user_id: UUID,
    size_bytes: int,
) -> None:
    """Batas laju, kuota tenant, dan batas per pengguna sebelum menerbitkan tiket unggah.

    Mengambil `lock_quota`; baris tiketnya ditulis pemanggil di transaksi yang sama."""
    quota = await entitlements.limit("attachment_bytes")
    # Semua hitungan di bawah berjalan di bawah kunci per tenant, juga untuk paket tanpa batas:
    # permintaan paralel tak sama-sama lolos.
    await attachments.lock_quota()
    recent = await attachments.recent_requests(user_id, RATE_WINDOW)
    if recent >= settings.attachment_uploads_per_minute_per_user:
        raise UploadRateLimited()  # sebelum menjumlah pemakaian tenant (lebih mahal)
    ttls = {
        "pending_ttl_seconds": settings.attachment_pending_ttl_seconds,
        "upload_url_ttl_seconds": settings.attachment_upload_url_ttl_seconds,
    }
    if quota is not None:
        used = await attachments.usage_bytes(**ttls)
        if used + size_bytes > quota:
            raise PlanLimitExceeded("attachment_bytes", limit=quota, current=used)
    # Satu pengguna tak boleh memesan seluruh kuota lewat unggahan yang tak pernah selesai.
    pending_count, pending = await attachments.pending_of(user_id, **ttls)
    pending_max = settings.attachment_pending_max_files_per_user * settings.attachment_max_bytes
    if (
        pending + size_bytes > pending_max
        or pending_count >= settings.attachment_pending_max_count_per_user
    ):
        raise PendingLimitExceeded()


async def reserve_external_upload(
    session: AsyncSession,
    *,
    settings: Settings,
    parent_model: str,
    parent_id: UUID,
    size_bytes: int,
    external_key: str,
    entitlements: Entitlements | None = None,
) -> None:
    """Tiket unggah untuk objek di luar skema lampiran (mis. logo, #247): batas laju & kuota sama
    dengan lampiran. Pemanggil WAJIB sudah memeriksa izin & scope induk, lalu commit.

    Barisnya `pending` biasa dengan kunci tiruan milik baris itu sendiri (tak pernah ada URL-nya),
    sehingga `confirm` tak bisa menyentuh objeknya. `external_key` = kunci objek yang diunggah:
    pemasangnya wajib memanggil `claim_external_upload`, selain itu GC menghapusnya."""
    user_id = current_user_id()
    if user_id is None:
        raise ParentForbidden()
    attachments = AttachmentRepository(session)
    await _check_upload_limits(
        attachments, entitlements or EntitlementService(session), settings, user_id, size_bytes
    )
    ticket_id = uuid7()
    await attachments.create(
        {
            "id": ticket_id,
            "parent_model": parent_model,
            "parent_id": parent_id,
            "storage_key": tenant_key("upload-tickets", str(ticket_id)),
            "filename": "upload-ticket",
            "size_bytes": size_bytes,
            "uploaded_by": user_id,
            "status": STATUS_PENDING,
            "external_key": assert_tenant_owned(external_key),
        }
    )


async def claim_external_upload(session: AsyncSession, key: str) -> bool:
    """Panggil di transaksi yang memasang objek `reserve_external_upload`; False → tolak."""
    return await AttachmentRepository(session).claim_external_key(key)


async def count_deleted_files(
    session: AsyncSession, parent_model: str, parent_id: UUID, *, after: datetime, until: datetime
) -> int:
    """Berkas yang dihapus satu per satu dari record ini dalam rentang waktu itu (API publik)."""
    return await AttachmentRepository(session).count_deleted(
        parent_model, parent_id, after=after, until=until
    )


async def attachment_usage_bytes(session: AsyncSession, *, pending_ttl_seconds: int) -> int:
    """Byte lampiran terpakai tenant konteks (API publik; aturan sama dengan kuota upload)."""
    return await AttachmentRepository(session).usage_bytes(pending_ttl_seconds=pending_ttl_seconds)


def upload_key(attachment_id: UUID) -> str:
    return tenant_key("attachments", f"{attachment_id}.upload")


def final_key(attachment_id: UUID) -> str:
    return tenant_key("attachments", str(attachment_id))


async def soft_delete_for_parent(
    session: AsyncSession, parent_model: str, parent_id: UUID, *, batch_id: UUID | None = None
) -> UUID:
    """Dipanggil service induk saat soft delete (P1-10): lampiran ikut tersembunyi, satu batch."""
    return await AttachmentRepository(session).soft_delete_for_parent(
        parent_model, parent_id, batch_id=batch_id
    )


async def restore_for_parent(
    session: AsyncSession,
    parent_model: str,
    parent_id: UUID,
    batch_id: UUID,
    *,
    pending_ttl_seconds: int,
    entitlements: Entitlements | None = None,
) -> None:
    """Dipanggil restore Recycle Bin (#238): lampiran batch induk itu terlihat lagi.

    Restore = penambahan (ADR 0020 §5): byte `ready` yang kembali dicek terhadap kuota paket di
    bawah kunci kuota tenant; terlampaui → 409 `plan.limit_exceeded`, pemanggil membatalkan semua.
    """
    attachments = AttachmentRepository(session)
    adding = await attachments.restorable_bytes(parent_model, parent_id, batch_id)
    if adding:
        quota = await (entitlements or EntitlementService(session)).limit("attachment_bytes")
        if quota is None:  # tanpa batas: tetap diserialkan (lihat `lock_quota`)
            await attachments.lock_quota()
        else:
            used = await attachments.used_bytes(pending_ttl_seconds=pending_ttl_seconds)
            if used + adding > quota:
                raise PlanLimitExceeded("attachment_bytes", limit=quota, current=used)
    await attachments.restore_for_parent(parent_model, parent_id, batch_id)
