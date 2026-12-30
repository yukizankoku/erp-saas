"""Soft delete berantai, Recycle Bin, restore, purge & audit (CORE-REC-01..06; ADR 0013)."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.framework.errors import (
    PermissionDenied,
    PurgeBlocked,
    PurgeExempt,
    PurgeUnsupported,
    RecordNotFound,
    RecordPostedLocked,
    RecycleEntityUnknown,
    RestoreConflict,
    RestoreParentDeleted,
)
from app.framework.recycle import (
    PURGE_JOB_NAME,
    RecycleBinService,
    enqueue_purge_job,
    record_models,
    recycle_children,
    run_purge_job,
)
from tests.integration.models import (
    LegalDocRepository,
    LockedNoteRepository,
    RecycleDoc,
    RecycleDocRepository,
    RecycleLineRepository,
)

Factory = async_sessionmaker[AsyncSession]


async def _doc(
    factory: Factory, tenant: UUID, code: str, lines: int = 2, status: str = "draft", **values: Any
) -> UUID:
    async with factory() as session:
        with tenant_context(tenant, user_id=uuid7()):
            first = "draft" if lines else status  # diposting setelah barisnya lengkap (#341)
            doc = await RecycleDocRepository(session).create(
                {"code": code, "status": first, **values}
            )
            for n in range(lines):
                await RecycleLineRepository(session).create({"doc_id": doc.id, "label": f"l{n}"})
            doc.status = status
            await session.commit()
            return doc.id


async def _delete(factory: Factory, tenant: UUID, doc_id: UUID, user: UUID | None = None) -> UUID:
    async with factory() as session:
        with tenant_context(tenant, user_id=user or uuid7()):
            repo = RecycleDocRepository(session)
            doc = await repo.get(doc_id)
            assert doc is not None
            batch = await repo.soft_delete(doc_id, expected_version=doc.version)
            await session.commit()
            return batch


async def _scalar(admin: AsyncEngine, sql: str, **params: Any) -> Any:
    async with admin.connect() as conn:
        return (await conn.execute(text(sql), params)).scalar_one()


async def _audit_actions(admin: AsyncEngine, tenant: UUID, entity: str, id: UUID) -> list[str]:
    async with admin.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT action FROM audit_log WHERE tenant_id = :t AND entity_type = :e "
                "AND entity_id = :i ORDER BY occurred_at, id"
            ),
            {"t": tenant, "e": entity, "i": id},
        )
        return [r[0] for r in rows]


async def test_delete_parent_cascades_children_with_same_batch_and_restore_brings_them_back(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    doc_id = await _doc(session_factory, tenant, "D-1", lines=2)
    batch = await _delete(session_factory, tenant, doc_id)
    batches = await _scalar(
        admin_engine,
        "SELECT count(*) FROM rls_test_recycle_lines WHERE doc_id = :d "
        "AND delete_batch_id = :b AND deleted_at IS NOT NULL",
        d=doc_id,
        b=batch,
    )
    assert batches == 2

    async with session_factory() as session:
        with tenant_context(tenant):
            service = RecycleBinService.system(session)
            page = await service.list_deleted("rls_test_recycle_docs")
            assert [i.id for i in page.items] == [doc_id]
            assert page.items[0].delete_batch_id == batch
            outcome = await service.restore("rls_test_recycle_docs", doc_id)
            await session.commit()
    assert {t for t, _ in outcome.restored} == {"rls_test_recycle_docs", "rls_test_recycle_lines"}
    assert len(outcome.restored) == 3
    active = await _scalar(
        admin_engine,
        "SELECT count(*) FROM rls_test_recycle_lines WHERE doc_id = :d AND deleted_at IS NULL "
        "AND delete_batch_id IS NULL",
        d=doc_id,
    )
    assert active == 2


async def test_restore_only_children_of_same_batch(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    doc_id = await _doc(session_factory, tenant, "D-2", lines=2)
    async with session_factory() as session:  # satu anak dihapus lebih dulu (batch lain)
        with tenant_context(tenant, user_id=uuid7()):
            lines = RecycleLineRepository(session)
            first = (await lines.list()).items[0]
            await lines.soft_delete(first.id, expected_version=first.version)
            await session.commit()
    await _delete(session_factory, tenant, doc_id)
    async with session_factory() as session:
        with tenant_context(tenant):
            await RecycleBinService.system(session).restore("rls_test_recycle_docs", doc_id)
            await session.commit()
    active = await _scalar(
        admin_engine,
        "SELECT count(*) FROM rls_test_recycle_lines WHERE doc_id = :d AND deleted_at IS NULL",
        d=doc_id,
    )
    assert active == 1  # anak batch lama tetap di Recycle Bin


async def test_restore_unique_conflict_is_rejected_and_data_untouched(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    old = await _doc(session_factory, tenant, "DUP", lines=1)
    await _delete(session_factory, tenant, old)
    await _doc(session_factory, tenant, "DUP", lines=0)  # kode dipakai record baru
    async with session_factory() as session:
        with tenant_context(tenant):
            service = RecycleBinService.system(session)
            with pytest.raises(RestoreConflict) as info:
                await service.restore("rls_test_recycle_docs", old)
            assert info.value.code == "recycle.restore_conflict"
            assert info.value.status_code == 409
            # Sesi tetap sehat & bisa dipakai (savepoint dibatalkan), data tidak berubah.
            assert (await service.list_deleted("rls_test_recycle_docs")).items[0].id == old
            results = await service.restore_many([("rls_test_recycle_docs", old)])
            assert results[0].ok is False and results[0].code == "recycle.restore_conflict"
            await session.commit()
    row = await _scalar(
        admin_engine,
        "SELECT (deleted_at IS NOT NULL)::int FROM rls_test_recycle_docs WHERE id = :i",
        i=old,
    )
    assert row == 1
    lines_active = await _scalar(
        admin_engine,
        "SELECT count(*) FROM rls_test_recycle_lines WHERE doc_id = :d AND deleted_at IS NULL",
        d=old,
    )
    assert lines_active == 0  # anak tidak ikut pulih sebagian


async def test_restore_child_requires_active_parent(session_factory: Factory) -> None:
    tenant = uuid7()
    doc_id = await _doc(session_factory, tenant, "P-1", lines=1)
    await _delete(session_factory, tenant, doc_id)
    async with session_factory() as session:
        with tenant_context(tenant):
            service = RecycleBinService.system(session)
            items = (await service.list_deleted("rls_test_recycle_lines")).items
            with pytest.raises(RestoreParentDeleted):
                await service.restore("rls_test_recycle_lines", items[0].id)


async def test_posted_record_cannot_be_edited(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    draft = await _doc(session_factory, tenant, "DRAFT", lines=0)
    posted = await _doc(session_factory, tenant, "POSTED", lines=0, status="posted")
    async with session_factory() as session:
        with tenant_context(tenant):
            repo = RecycleDocRepository(session)
            assert (await repo.update(draft, {"title": "baru"}, expected_version=1)).version == 2
            # Juga tidak bisa "dibuka" dulu dengan mengembalikan statusnya.
            for values in ({"title": "ubah"}, {"status": "draft"}):
                with pytest.raises(RecordPostedLocked):
                    await repo.update(posted, values, expected_version=1)
            await session.commit()
    title = "SELECT title || '/' || status || '/' || version FROM rls_test_recycle_docs WHERE id=:i"
    assert await _scalar(admin_engine, title, i=posted) == "/posted/1"


async def test_posted_record_cannot_be_deleted(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    doc_id = await _doc(session_factory, tenant, "POSTED", lines=1, status="posted")
    with pytest.raises(RecordPostedLocked) as info:
        await _delete(session_factory, tenant, doc_id)
    assert info.value.status_code == 422 and info.value.code == "record.posted_locked"
    assert (
        await _scalar(
            admin_engine,
            "SELECT count(*) FROM rls_test_recycle_docs WHERE id = :i AND deleted_at IS NULL",
            i=doc_id,
        )
        == 1
    )


async def test_audit_records_delete_restore_and_purge(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    doc_id = await _doc(session_factory, tenant, "AUD", lines=1)
    await _delete(session_factory, tenant, doc_id)
    async with session_factory() as session:
        with tenant_context(tenant, user_id=uuid7()):
            await RecycleBinService.system(session).restore("rls_test_recycle_docs", doc_id)
            await session.commit()
    await _delete(session_factory, tenant, doc_id)
    async with session_factory() as session:
        with tenant_context(tenant, user_id=uuid7()):
            summary = await RecycleBinService.system(session).purge("rls_test_recycle_docs", doc_id)
            await session.commit()
    assert summary.purged == 2  # anak lebih dulu, lalu induk
    assert await _audit_actions(admin_engine, tenant, "rls_test_recycle_docs", doc_id) == [
        "create",
        "delete",
        "restore",
        "delete",
        "purge",
    ]
    assert (
        await _scalar(
            admin_engine, "SELECT count(*) FROM rls_test_recycle_docs WHERE id = :i", i=doc_id
        )
        == 0
    )
    purged_lines = await _scalar(
        admin_engine,
        "SELECT count(*) FROM audit_log WHERE tenant_id = :t AND action = 'purge' "
        "AND entity_type = 'rls_test_recycle_lines'",
        t=tenant,
    )
    assert purged_lines == 1


async def test_tenant_isolation_for_list_restore_and_purge(session_factory: Factory) -> None:
    a, b = uuid7(), uuid7()
    doc_id = await _doc(session_factory, a, "ISO", lines=1)
    await _delete(session_factory, a, doc_id)
    async with session_factory() as session:
        with tenant_context(b):
            service = RecycleBinService.system(session)
            assert (await service.list_deleted()).items == []
            with pytest.raises(RecordNotFound):
                await service.restore("rls_test_recycle_docs", doc_id)
            with pytest.raises(RecordNotFound):
                await service.purge("rls_test_recycle_docs", doc_id)
    async with session_factory() as session:  # tetap utuh di tenant pemilik
        with tenant_context(a):
            items = (await RecycleBinService.system(session).list_deleted()).items
            assert doc_id in {i.id for i in items} and len(items) == 2  # induk + 1 anak


async def test_purge_exempt_unsupported_unknown_and_active_not_deleted(
    session_factory: Factory,
) -> None:
    tenant = uuid7()
    async with session_factory() as session:
        with tenant_context(tenant, user_id=uuid7()):
            legal = await LegalDocRepository(session).create({"name": "Faktur pajak"})
            note = await LockedNoteRepository(session).create({"name": "n"})
            await LegalDocRepository(session).soft_delete(legal.id, expected_version=legal.version)
            await LockedNoteRepository(session).soft_delete(note.id, expected_version=note.version)
            active = await RecycleDocRepository(session).create({"code": "ACT"})
            await session.commit()
            service = RecycleBinService.system(session)
            with pytest.raises(PurgeExempt):
                await service.purge("rls_test_legal_docs", legal.id)
            with pytest.raises(PurgeUnsupported):
                await service.purge("rls_test_locked_notes", note.id)
            with pytest.raises(RecycleEntityUnknown):
                await service.purge("nope", legal.id)
            with pytest.raises(RecordNotFound):  # belum terhapus: bukan urusan Recycle Bin
                await service.purge("rls_test_recycle_docs", active.id)
            items = (await service.list_deleted(module=None)).items
            by_type = {i.entity_type: i for i in items}
            assert by_type["rls_test_legal_docs"].purge_at is None  # dikecualikan
            assert by_type["rls_test_locked_notes"].purge_at is not None


async def test_list_filters_search_and_global(session_factory: Factory) -> None:
    tenant = uuid7()
    user_a, user_b = uuid7(), uuid7()
    d1 = await _doc(session_factory, tenant, "ALPHA-1", lines=0, title="Pesanan satu")
    d2 = await _doc(session_factory, tenant, "BETA-2", lines=0, title="100%_diskon")
    await _delete(session_factory, tenant, d1, user=user_a)
    batch2 = await _delete(session_factory, tenant, d2, user=user_b)
    async with session_factory() as session:
        with tenant_context(tenant):
            svc = RecycleBinService.system(session)
            assert {i.id for i in (await svc.list_deleted()).items} == {d1, d2}
            assert [i.id for i in (await svc.list_deleted(query="alpha")).items] == [d1]
            assert [i.id for i in (await svc.list_deleted(query="100%_")).items] == [d2]
            assert (await svc.list_deleted(query="%")).items[0].id == d2  # wildcard di-escape
            assert [i.id for i in (await svc.list_deleted(deleted_by=user_a)).items] == [d1]
            assert [i.id for i in (await svc.list_deleted(batch_id=batch2)).items] == [d2]
            future = datetime.now(UTC) + timedelta(days=1)
            assert (await svc.list_deleted(deleted_from=future)).items == []
            page1 = await svc.list_deleted("rls_test_recycle_docs", page=1, page_size=1)
            assert len(page1.items) == 1 and page1.has_more
            page2 = await svc.list_deleted("rls_test_recycle_docs", page=2, page_size=1)
            assert len(page2.items) == 1 and not page2.has_more
            assert page1.items[0].id != page2.items[0].id
            with pytest.raises(RecycleEntityUnknown):
                await svc.list_deleted("nope")


async def test_purge_job_after_retention_and_enqueue(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    old = await _doc(session_factory, tenant, "OLD", lines=1)
    recent = await _doc(session_factory, tenant, "RECENT", lines=1)
    await _delete(session_factory, tenant, old)
    await _delete(session_factory, tenant, recent)
    # Mundurkan deleted_at "OLD" (induk & anak) melewati retensi 30 hari.
    async with admin_engine.begin() as conn:
        for table in ("rls_test_recycle_docs", "rls_test_recycle_lines"):
            await conn.execute(
                text(
                    f"UPDATE {table} SET deleted_at = now() - interval '40 days' "  # noqa: S608
                    "WHERE tenant_id = :t AND (id = :o OR doc_id = :o)"
                    if table.endswith("lines")
                    else f"UPDATE {table} SET deleted_at = now() - interval '40 days' "  # noqa: S608
                    "WHERE tenant_id = :t AND id = :o"
                ),
                {"t": tenant, "o": old},
            )
    with tenant_context(tenant, user_id=None):
        summary = await run_purge_job(session_factory, {}, default_retention_days=30)
    assert summary.purged == 2
    remaining = await _scalar(
        admin_engine,
        "SELECT count(*) FROM rls_test_recycle_docs WHERE tenant_id = :t",
        t=tenant,
    )
    assert remaining == 1  # hanya RECENT; yang lewat retensi hilang
    # Retensi dapat diatur lewat payload job.
    with tenant_context(tenant):
        summary = await run_purge_job(
            session_factory, {"retention_days": 1}, now=datetime.now(UTC) + timedelta(days=2)
        )  # di bawah setelan (30) -> diabaikan (clamp)
        assert summary.purged == 0
        summary = await run_purge_job(
            session_factory, {"retention_days": 1}, now=datetime.now(UTC) + timedelta(days=31)
        )
    assert summary.purged == 2
    purge_rows = await _scalar(
        admin_engine,
        "SELECT count(*) FROM audit_log WHERE tenant_id = :t AND action = 'purge'",
        t=tenant,
    )
    assert purge_rows == 4


async def test_purge_job_skips_records_locked_by_others(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    """#241: record terkunci dilewati utuh dengan anaknya, tidak membatalkan purge record lain."""
    tenant = uuid7()
    locked = await _doc(session_factory, tenant, "LOCKED", lines=3)
    free = [await _doc(session_factory, tenant, f"FREE{i}", lines=0) for i in range(2)]
    for doc in (locked, *free):
        await _delete(session_factory, tenant, doc)
    later = datetime.now(UTC) + timedelta(days=31)
    async with admin_engine.connect() as holder:
        await holder.execute(
            text("SELECT 1 FROM rls_test_recycle_docs WHERE id = :i FOR UPDATE"), {"i": locked}
        )
        with tenant_context(tenant, user_id=None):
            async with session_factory() as session:
                await session.execute(text("SET LOCAL lock_timeout = '200ms'"))
                summary = await RecycleBinService.system(session).purge_expired(now=later)
                await session.commit()
        await holder.rollback()
    left = "SELECT count(*) FROM rls_test_recycle_docs WHERE tenant_id = :t"
    assert await _scalar(admin_engine, left, t=tenant) == 1
    assert {i for _, i in summary.purged_ids} == set(free) and summary.skipped == 1
    lines = "SELECT count(*) FROM rls_test_recycle_lines WHERE tenant_id = :t"
    assert await _scalar(admin_engine, lines, t=tenant) == 3

    with tenant_context(tenant, user_id=None):
        await run_purge_job(session_factory, {}, now=later)  # dicoba lagi setelah kunci lepas
    assert await _scalar(admin_engine, left, t=tenant) == 0
    assert await _scalar(admin_engine, lines, t=tenant) == 0


async def test_purge_job_keeps_children_of_a_blocked_parent_restorable(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Induk yang tak bisa di-purge tidak kehilangan anaknya; anak yang dihapus sendiri tetap."""
    tenant = uuid7()
    doc_id = await _doc(session_factory, tenant, "POSTED", lines=2)
    lines = "SELECT count(*) FROM rls_test_recycle_lines WHERE tenant_id = :t"
    async with session_factory() as session:
        with tenant_context(tenant, user_id=uuid7()):
            repo = RecycleLineRepository(session)
            alone = await repo.create({"doc_id": doc_id, "label": "alone"})
            await repo.soft_delete(alone.id, expected_version=alone.version)
            await session.commit()
    await _delete(session_factory, tenant, doc_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE rls_test_recycle_docs SET status = 'posted' WHERE id = :i"), {"i": doc_id}
        )
    later = datetime.now(UTC) + timedelta(days=31)
    with tenant_context(tenant, user_id=None):
        summary = await run_purge_job(session_factory, {}, now=later)
    assert [i for _, i in summary.purged_ids] == [alone.id] and summary.skipped == 1
    assert await _scalar(admin_engine, lines, t=tenant) == 2


async def test_purge_job_reaches_records_behind_blocked_ones(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    """#248: record tertua yang tertahan permanen tidak menyumbat antrean model itu."""
    tenant = uuid7()
    blocked = [await _doc(session_factory, tenant, f"B{i}", lines=0) for i in range(3)]
    free = [await _doc(session_factory, tenant, f"F{i}", lines=0) for i in range(2)]
    for doc in (*blocked, *free):
        await _delete(session_factory, tenant, doc)
    async with admin_engine.begin() as conn:
        await conn.execute(  # `deleted_at` sama: halaman berikutnya ditentukan id
            text(
                "UPDATE rls_test_recycle_docs SET deleted_at = now(), "
                "status = CASE WHEN id = ANY(:b) THEN 'posted' ELSE status END WHERE tenant_id = :t"
            ),
            {"b": blocked, "t": tenant},
        )
    later = datetime.now(UTC) + timedelta(days=31)
    for expected in free:  # batas = jumlah yang berhasil di-purge per run
        with tenant_context(tenant, user_id=None):
            async with session_factory() as session:
                summary = await RecycleBinService.system(session).purge_expired(
                    now=later, limit_per_model=1
                )
                await session.commit()
        assert [i for _, i in summary.purged_ids] == [expected] and summary.skipped == 3


async def test_purge_job_stops_at_its_time_budget(
    session_factory: Factory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Run berhenti lebih awal dan menyimpan hasilnya, bukan melampaui lease job."""
    tenant = uuid7()
    for i in range(3):
        await _delete(session_factory, tenant, await _doc(session_factory, tenant, f"D{i}", 0))
    later = datetime.now(UTC) + timedelta(days=31)
    clock = iter([0.0, 0.0, 299.0, 300.0])  # mulai, lalu sekali per record
    with monkeypatch.context() as patch, tenant_context(tenant, user_id=None):
        patch.setattr("app.framework.recycle.monotonic", lambda: next(clock))
        async with session_factory() as session:
            with caplog.at_level("WARNING", logger="app.framework.recycle"):
                summary = await RecycleBinService.system(session).purge_expired(now=later)
            await session.commit()
    assert summary.purged == 2 and "stopped early" in caplog.text
    with tenant_context(tenant, user_id=None):
        assert (await run_purge_job(session_factory, {}, now=later)).purged == 1


async def test_purge_job_bounds_lock_wait_unless_caller_did(session_factory: Factory) -> None:
    tenant, show = uuid7(), text("SELECT current_setting('lock_timeout')")
    with tenant_context(tenant, user_id=None):
        async with session_factory() as session:
            await RecycleBinService.system(session).purge_expired()
            assert await session.scalar(show) == "3s"
        async with session_factory() as session:
            await session.execute(text("SET LOCAL lock_timeout = '200ms'"))
            await RecycleBinService.system(session).purge_expired()
            assert await session.scalar(show) == "200ms"


async def test_purge_blocked_when_child_deleted_later_than_cutoff(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant = uuid7()
    doc_id = await _doc(session_factory, tenant, "SKIP", lines=1)
    await _delete(session_factory, tenant, doc_id)
    async with admin_engine.begin() as conn:  # induk kedaluwarsa, anaknya baru saja dihapus
        await conn.execute(
            text(
                "UPDATE rls_test_recycle_docs SET deleted_at = now() - interval '40 days' "
                "WHERE id = :i"
            ),
            {"i": doc_id},
        )
    async with session_factory() as session:
        with tenant_context(tenant):
            svc = RecycleBinService.system(session, retention_days=30)
            result = await svc.purge_expired()
            assert (result.purged, result.skipped) == (0, 1)  # ditahan, tidak error
            with pytest.raises(PurgeBlocked):
                await svc._purge_one(
                    RecycleDoc, doc_id, cutoff=datetime.now(UTC) - timedelta(days=30)
                )
            await session.commit()
    assert (
        await _scalar(
            admin_engine, "SELECT count(*) FROM rls_test_recycle_docs WHERE id = :i", i=doc_id
        )
        == 1
    )


async def test_enqueue_purge_job_is_daily_idempotent() -> None:
    class FakeQueue:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, Any], str | None]] = []

        async def enqueue(
            self,
            name: str,
            payload: dict[str, Any],
            *,
            run_at: datetime | None = None,
            max_attempts: int = 5,
            idempotency_key: str | None = None,
        ) -> str:
            self.calls.append((name, payload, idempotency_key))
            return "id"

    queue = FakeQueue()
    day = datetime(2027, 1, 2, 3, tzinfo=UTC)
    await enqueue_purge_job(queue, retention_days=45, run_at=day)
    assert queue.calls == [(PURGE_JOB_NAME, {"retention_days": 45}, f"{PURGE_JOB_NAME}:2027-01-02")]


# ---------------------------------------------------- otorisasi, opt-in, scope (review PR #80)


async def test_non_recyclable_models_are_unknown_and_unlisted(
    session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Eskalasi: restore `iam_membership_roles` lewat bin melewati guard IAM → harus 'tak ada'."""
    from tests.integration.models import AuditProbe, AuditProbeRepository

    tenant = uuid7()
    async with session_factory() as session:
        with tenant_context(tenant, user_id=uuid7()):
            probe = await AuditProbeRepository(session).create({"name": "x"})
            await AuditProbeRepository(session).soft_delete(
                probe.id, expected_version=probe.version
            )
            await session.commit()
            svc = RecycleBinService.system(session)
            for entity in (
                "iam_membership_roles",
                "iam_membership_scopes",
                "iam_roles",
                "tenant_modules",
                AuditProbe.__tablename__,
            ):
                with pytest.raises(RecycleEntityUnknown):
                    await svc.restore(entity, probe.id)
                with pytest.raises(RecycleEntityUnknown):
                    await svc.purge(entity, probe.id)
                with pytest.raises(RecycleEntityUnknown):
                    await svc.list_deleted(entity)
            assert all(
                i.entity_type != AuditProbe.__tablename__ for i in (await svc.list_deleted()).items
            )


def test_security_sensitive_models_are_not_recyclable() -> None:
    # Pastikan model IAM/enablement/auth/penomoran terdaftar & tidak pernah opt-in.
    import app.modules.registry  # noqa: F401
    from app.framework.recycle import record_models, recyclable_models

    sensitive = {
        name
        for name, model in record_models().items()
        if model.__module__.split(".")[:3]
        in (["app", "modules", "iam"], ["app", "modules", "enablement"], ["app", "modules", "auth"])
    }
    assert {"iam_membership_roles", "iam_roles", "tenant_modules"} <= sensitive
    assert not sensitive & set(recyclable_models())


async def test_permissions_are_checked_per_entity(session_factory: Factory) -> None:
    tenant = uuid7()
    doc_id = await _doc(session_factory, tenant, "PERM", lines=0)
    await _delete(session_factory, tenant, doc_id)
    full = {
        "core.recycle.view",
        "core.recycle.restore",
        "core.recycle.purge",
        "org.company.view",
        "org.company.delete",
    }
    async with session_factory() as session:
        with tenant_context(tenant):
            none = RecycleBinService(session)  # fail-closed tanpa permission
            with pytest.raises(PermissionDenied):
                await none.list_deleted("rls_test_recycle_docs")
            assert (await none.list_deleted()).items == []
            for missing in full:  # tiap permission yang kurang menolak restore/purge/list
                svc = RecycleBinService(session, permissions=full - {missing})
                if missing in ("core.recycle.restore", "org.company.delete"):
                    with pytest.raises(PermissionDenied):
                        await svc.restore("rls_test_recycle_docs", doc_id)
                if missing in ("core.recycle.purge", "org.company.delete"):
                    with pytest.raises(PermissionDenied):
                        await svc.purge("rls_test_recycle_docs", doc_id)
                if missing in ("core.recycle.view", "org.company.view"):
                    with pytest.raises(PermissionDenied):
                        await svc.list_deleted("rls_test_recycle_docs")
            ok = RecycleBinService(session, permissions=full)
            assert len((await ok.list_deleted("rls_test_recycle_docs")).items) == 1
            results = await RecycleBinService(
                session, permissions=full - {"core.recycle.restore"}
            ).restore_many([("rls_test_recycle_docs", doc_id)])
            assert results[0].code == "permission.denied"
            await ok.restore("rls_test_recycle_docs", doc_id)


async def test_purge_expired_requires_system_service(session_factory: Factory) -> None:
    async with session_factory() as session:
        with tenant_context(uuid7()), pytest.raises(PermissionDenied):
            await RecycleBinService(session, permissions={"core.recycle.purge"}).purge_expired()


def test_parent_mapping_uses_only_id_columns() -> None:
    from app.framework.recycle import parents_of
    from app.modules.org.models import Warehouse

    pairs = {(p.__tablename__, attr) for p, attr in parents_of(Warehouse)}
    assert ("branches", "branch_id") in pairs and ("companies", "company_id") in pairs
    assert ("branches", "company_id") not in pairs


async def _recycle_config_errors(session: AsyncSession) -> list[str]:
    """Induk ber-`__recycle_children__` harus bisa di-purge: anak sebatch hanya ikut induknya."""
    errors: list[str] = []
    service = RecycleBinService.system(session)
    for name, model in record_models().items():
        children = [child for child, _ in recycle_children(model)]  # nama/FK salah → ValueError
        if not children:
            continue
        if not getattr(model, "__recyclable__", False):
            errors.append(f"{name}: parent is not recyclable")
        if getattr(model, "__purge_exempt__", False):
            continue  # retensi legal: induk dan anaknya sengaja disimpan
        for m in (model, *children):
            if not await service._has_delete_privilege(m):
                errors.append(f"{m.__tablename__}: runtime role cannot DELETE")  # type: ignore[attr-defined]
        if model in children:  # baris yang menunjuk dirinya sendiri tak pernah selesai di-purge
            errors.append(f"{name}: self-referencing children need a row <> parent CHECK")
    return errors


async def test_recycle_children_configuration_is_purgeable(
    session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#248: salah konfigurasi membuat anak tersimpan melewati retensi tanpa jejak."""
    import app.modules.registry  # noqa: F401

    async with session_factory() as session:
        with tenant_context(uuid7(), user_id=None):
            assert await _recycle_config_errors(session) == []
            monkeypatch.setattr(RecycleDoc, "__recyclable__", False)
            assert await _recycle_config_errors(session) == [
                "rls_test_recycle_docs: parent is not recyclable"
            ]
