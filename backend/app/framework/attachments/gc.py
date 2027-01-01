"""GC lampiran `pending` kedaluwarsa (CORE-ATT-01..04, #87).

Job tenant `attachments.gc_pending` (dijalankan runner dalam `tenant_context`):
- `pending` lewat `attachment_pending_ttl_seconds` → `rejected` (alasan `expired`) + hapus objek
  `<id>.upload`. Tanpa DELETE baris (`app_runtime` tak punya hak itu).
- `rejected` (juga `deleted` #319 dan `parent_purged` dari purge Recycle Bin, #125) → pastikan
  objek upload/final/`storage_key` terhapus, diulang sampai berhasil (`delete` idempoten), lalu
  baris ditandai `objects_deleted_at` dan tidak dipindai lagi.
- `ready` yang URL unggahnya sudah mati → hapus `<id>.upload` (PUT ulang setelah konfirmasi),
  lalu tandai `upload_deleted_at` (#247).
- Tiket unggah luar skema (`external_key`, mis. logo) yang `rejected` dan tak pernah dipasang →
  objeknya ikut dihapus, kecuali masih dirujuk kolom `__purge_storage_keys__` induknya (#247).
Status `rejected` di-commit lebih dulu, baru objek dihapus di luar transaksi.
Batch terbatas (`BATCH_SIZE` x `MAX_BATCHES` per run); baris dikunci `FOR UPDATE SKIP LOCKED`
sehingga GC paralel/konfirmasi bersamaan tak saling timpa. Kegagalan hapus objek per baris dicatat
dan tidak menggagalkan batch; baris tetap `rejected` sehingga dicoba lagi di run berikutnya.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.db import get_engine
from app.core.ports.jobs import JobQueue, job_handlers
from app.core.ports.providers import get_storage
from app.core.ports.storage import InvalidStorageKey, ObjectStorage, assert_tenant_owned
from app.core.tenancy.context import require_tenant_id, tenant_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.attachments.access import parent_class
from app.framework.attachments.models import (
    STATUS_PENDING,
    STATUS_READY,
    STATUS_REJECTED,
    Attachment,
)
from app.framework.attachments.service import final_key, upload_key

logger = logging.getLogger(__name__)

JOB_NAME = "attachments.gc_pending"
BATCH_SIZE = 100
MAX_BATCHES = 20
# Umur terpanjang signed URL unggah. Sampai lewat, objek yang sudah dihapus masih bisa diunggah
# ulang, jadi barisnya diperiksa lagi di run berikutnya dan belum ditandai bersih.
UPLOAD_URL_MAX_AGE = timedelta(days=1)
# Kelonggaran selisih jam di atas umur URL unggah lampiran sebelum tahap 3 menyapu `.upload`.
UPLOAD_SWEEP_MARGIN = timedelta(minutes=5)

Clock = Callable[[], datetime]
SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True, slots=True)
class GcResult:
    expired: int = 0
    cleaned: int = 0
    failures: int = 0
    uploads_swept: int = 0


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _unused(factory: SessionFactory, parent_model: str, key: str) -> bool:
    """`key` tak dirujuk kolom kunci storage model induknya (juga record di Recycle Bin).

    Model tak dikenal / tanpa kolom kunci → False (fail-closed: objek dibiarkan)."""
    model = parent_class(parent_model)
    columns: tuple[str, ...] = getattr(model, "__purge_storage_keys__", ())
    if model is None or not columns:
        return False
    async with factory() as session, session.begin():
        tenant_id = await ensure_tenant_bound(session)
        stmt = (
            sa.select(model.id)
            .where(
                model.tenant_id == tenant_id,
                sa.or_(*(getattr(model, column) == key for column in columns)),
            )
            .limit(1)
        )
        return (await session.scalar(stmt)) is None


async def _purge(
    storage: ObjectStorage, attachment_id: UUID, storage_key: str, external_key: str | None = None
) -> bool:
    """Hapus objek upload, final & `storage_key` lampiran; False bila ada yang gagal (di-log).

    `storage_key` mencakup objek luar skema lampiran yang dijadwalkan purge (mis. logo, #125);
    hanya kunci milik tenant konteks yang dihapus (kunci asing diabaikan, tak pernah lintas tenant).
    """
    keys = [upload_key(attachment_id), final_key(attachment_id)]
    for candidate in (storage_key, external_key):
        if candidate is None:
            continue
        try:
            extra = assert_tenant_owned(candidate)
        except InvalidStorageKey:
            logger.warning("attachment gc: storage key not tenant-owned, skipped")
        else:
            if extra not in keys:
                keys.append(extra)
    ok = True
    for key in keys:
        try:
            await storage.delete(key)
        except Exception:
            ok = False
            # Pesan tanpa key/tenant; detail pengecualian lewat exc_info.
            logger.warning("attachment gc: object delete failed", exc_info=True)
    return ok


async def gc_pending_attachments(
    factory: SessionFactory,
    storage: ObjectStorage,
    settings: Settings,
    *,
    clock: Clock = _utcnow,
    batch_size: int = BATCH_SIZE,
    max_batches: int = MAX_BATCHES,
) -> GcResult:
    """Satu run GC untuk tenant konteks. Idempoten; aman dijalankan paralel."""
    tenant_id = require_tenant_id()
    now = clock()
    ttl_cutoff = now - timedelta(seconds=settings.attachment_pending_ttl_seconds)
    settled_before = now - UPLOAD_URL_MAX_AGE
    expired = cleaned = failures = 0

    # Tahap 1: pending kedaluwarsa -> rejected (baris keluar dari filter, jadi tiap batch maju).
    for _ in range(max_batches):
        async with factory() as session, session.begin():
            await ensure_tenant_bound(session)
            rows = (
                await session.scalars(
                    sa.select(Attachment)
                    .where(
                        Attachment.tenant_id == tenant_id,
                        Attachment.status == STATUS_PENDING,
                        Attachment.created_at < ttl_cutoff,
                    )
                    .order_by(Attachment.id)
                    .limit(batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for row in rows:
                row.status = STATUS_REJECTED
                row.reject_reason = "expired"
            expired_ids = [(row.id, row.storage_key) for row in rows]
        # Status `rejected` sudah commit; objek dihapus di luar transaksi (lock baris dilepas).
        # Kegagalan hapus dicoba ulang oleh tahap 2 di run berikutnya.
        for attachment_id, storage_key in expired_ids:
            if not await _purge(storage, attachment_id, storage_key):
                failures += 1
        expired += len(expired_ids)
        if len(expired_ids) < batch_size:
            break

    # Tahap 2: rejected yang belum bersih -> pastikan objek terhapus (keyset by id).
    after: UUID | None = None
    for _ in range(max_batches):
        async with factory() as session, session.begin():
            await ensure_tenant_bound(session)
            stmt = (
                sa.select(
                    Attachment.id,
                    Attachment.storage_key,
                    Attachment.created_at,
                    Attachment.external_key,
                    Attachment.parent_model,
                )
                .where(
                    Attachment.tenant_id == tenant_id,
                    Attachment.status == STATUS_REJECTED,
                    Attachment.objects_deleted_at.is_(None),
                )
                .order_by(Attachment.id)
                .limit(batch_size)
            )
            if after is not None:
                stmt = stmt.where(Attachment.id > after)
            found = (await session.execute(stmt)).all()
        settled: list[UUID] = []
        for attachment_id, storage_key, created_at, external_key, parent_model in found:
            if external_key is not None and not await _unused(factory, parent_model, external_key):
                external_key = None
            if not await _purge(storage, attachment_id, storage_key, external_key):
                failures += 1
                continue
            cleaned += 1
            if created_at < settled_before:
                settled.append(attachment_id)
        if settled:
            async with factory() as session, session.begin():
                await ensure_tenant_bound(session)
                await session.execute(
                    sa.update(Attachment)
                    .where(Attachment.tenant_id == tenant_id, Attachment.id.in_(settled))
                    .values(objects_deleted_at=now)
                    .execution_options(synchronize_session=False)
                )
        if len(found) < batch_size:
            break
        after = found[-1][0]

    # Tahap 3: sisa `<id>.upload` baris `ready`. Hanya setelah URL unggahnya mati, jadi sekali hapus
    # cukup dan baris yang sudah ditandai tak pernah menghalangi baris berikutnya.
    swept = 0
    after = None
    url_ttl = timedelta(seconds=settings.attachment_upload_url_ttl_seconds)
    urls_dead_before = now - url_ttl - UPLOAD_SWEEP_MARGIN
    own_upload_key = sa.literal(f"t/{tenant_id}/attachments/") + sa.cast(Attachment.id, sa.Text)
    for _ in range(max_batches):
        async with factory() as session, session.begin():
            await ensure_tenant_bound(session)
            query = (
                sa.select(Attachment.id)
                .where(
                    Attachment.tenant_id == tenant_id,
                    Attachment.status == STATUS_READY,
                    Attachment.upload_deleted_at.is_(None),
                    Attachment.created_at < urls_dead_before,
                    Attachment.storage_key != own_upload_key + ".upload",
                )
                .order_by(Attachment.id)
                .limit(batch_size)
            )
            if after is not None:
                query = query.where(Attachment.id > after)
            ready = (await session.scalars(query)).all()
        done: list[UUID] = []
        for attachment_id in ready:
            try:
                await storage.delete(upload_key(attachment_id))
            except Exception:
                failures += 1
                logger.warning("attachment gc: object delete failed", exc_info=True)
            else:
                done.append(attachment_id)
        if done:
            async with factory() as session, session.begin():
                await ensure_tenant_bound(session)
                await session.execute(
                    sa.update(Attachment)
                    .where(Attachment.tenant_id == tenant_id, Attachment.id.in_(done))
                    .values(upload_deleted_at=now, updated_at=Attachment.updated_at)
                    .execution_options(synchronize_session=False)
                )
            swept += len(done)
        if len(ready) < batch_size:
            break
        after = ready[-1]
    if failures:
        logger.warning("attachment gc: %d object deletions failed; retried next run", failures)
    return GcResult(expired, cleaned, failures, swept)


@job_handlers.register(JOB_NAME)
async def _gc_pending_job(payload: dict[str, Any]) -> None:
    factory = async_sessionmaker(get_engine(), expire_on_commit=False)
    await gc_pending_attachments(factory, get_storage(), get_settings())


async def list_active_tenant_ids(factory: SessionFactory) -> list[UUID]:
    """Tenant aktif (tabel global `tenants`, SELECT untuk role aplikasi)."""
    async with factory() as session:
        rows = await session.execute(sa.text("SELECT id FROM tenants WHERE status = 'active'"))
        return [row[0] for row in rows]


async def enqueue_gc_for_active_tenants(
    queue: JobQueue,
    factory: SessionFactory,
    *,
    bucket: str | None = None,
    clock: Clock = _utcnow,
) -> int:
    """Enqueue satu job GC per tenant aktif (dipanggil penjadwal). Idempoten per `bucket`
    (default: jam UTC): pemanggilan ulang dalam jam yang sama tak menggandakan job."""
    key = bucket or clock().strftime("%Y%m%d%H")
    tenants = await list_active_tenant_ids(factory)
    for tenant_id in tenants:
        with tenant_context(tenant_id):
            await queue.enqueue(JOB_NAME, {}, idempotency_key=f"{JOB_NAME}:{key}", max_attempts=3)
    return len(tenants)
