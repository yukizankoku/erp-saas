"""Purge Recycle Bin membersihkan lampiran & logo lewat GC lampiran (#125, ADR 0013 addendum)."""
# ruff: noqa: F811

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.framework.attachments.gc import gc_pending_attachments
from app.framework.attachments.models import Attachment
from app.framework.attachments.service import soft_delete_for_parent
from app.framework.errors import PurgeAttachmentsUnmapped
from app.framework.recycle import RecycleBinService
from app.modules.org.models import Company
from app.modules.org.services import CompanyService
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.models import RecycleDoc, RecycleDocRepository
from tests.integration.test_attachments import (  # noqa: F401  (fixture & helper dipakai ulang)
    PDF,
    CountingStorage,
    att_tables,
    factory,
    make_company,
    new_tenant,
    registry,
    scope,
    settings,
    svc,
    upload,
)

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture(scope="session")
def company_delete_grant(database_url: str, att_tables: None) -> Iterator[None]:
    async def grant() -> None:
        engine = create_async_engine(database_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.execute(text(f"GRANT DELETE ON companies TO {APP_TEST_ROLE}"))
                await conn.execute(text(f"GRANT SELECT ON branches, warehouses TO {APP_TEST_ROLE}"))
        finally:
            await engine.dispose()

    asyncio.run(grant())
    yield


async def _confirmed(
    factory: Factory,
    storage: CountingStorage,
    registry: object,
    tenant: UUID,
    user: UUID,
    parent: UUID,
) -> UUID:
    att = await upload(factory, storage, registry, tenant, user, parent)  # type: ignore[arg-type]
    async with scope(factory, tenant, user) as s:
        await svc(s, storage, registry).confirm_upload(att)  # type: ignore[arg-type]
    return att


async def _delete_company(factory: Factory, tenant: UUID, user: UUID, company: UUID) -> None:
    async with scope(factory, tenant, user) as s:
        row = (await s.scalars(select(Company).where(Company.id == company))).one()
        await soft_delete_for_parent(s, "org.company", company)
        await s.flush()
        await s.refresh(row)
        await CompanyService(s).soft_delete(company, expected_version=row.version)


async def _purge(factory: Factory, tenant: UUID, user: UUID, table: str, id: UUID) -> None:
    async with factory() as session:
        with tenant_context(tenant, user_id=user):
            await RecycleBinService.system(session).purge(table, id)
            await session.commit()


async def test_purge_company_marks_attachments_schedules_logo_and_gc_deletes_objects(
    factory: Factory, admin_engine: AsyncEngine, registry: object, company_delete_grant: None
) -> None:
    storage = CountingStorage()
    a, b, user = await new_tenant(admin_engine), await new_tenant(admin_engine), uuid7()
    ca, cb = await make_company(factory, a, user), await make_company(factory, b, user)
    ready_a = await _confirmed(factory, storage, registry, a, user, ca)
    pending_a = await upload(factory, storage, registry, a, user, ca)  # type: ignore[arg-type]
    ready_b = await _confirmed(factory, storage, registry, b, user, cb)
    logo_a, logo_b = f"t/{a}/logos/{ca}", f"t/{b}/logos/{cb}"
    with tenant_context(a):
        await storage.put(logo_a, b"png", "image/png")
    with tenant_context(b):
        await storage.put(logo_b, b"png", "image/png")
    for tenant, company, key in ((a, ca, logo_a), (b, cb, logo_b)):
        async with scope(factory, tenant, user) as s:
            (await s.scalars(select(Company).where(Company.id == company))).one().logo_key = key
    await _delete_company(factory, a, user, ca)

    await _purge(factory, a, user, "companies", ca)

    # Lampiran tertandai rejected; objek BELUM dihapus sebelum GC (setelah commit).
    async with scope(factory, a, user) as s:
        rows = (await s.scalars(select(Attachment).where(Attachment.parent_id == ca))).all()
    assert len(rows) == 3  # 2 lampiran + 1 penjadwal logo
    assert {r.status for r in rows} == {"rejected"}
    assert {r.reject_reason for r in rows} == {"parent_purged"}
    with tenant_context(a):
        assert await storage.exists(f"t/{a}/attachments/{ready_a}")
        assert await storage.exists(logo_a)
        result = await gc_pending_attachments(
            factory, storage, settings(), clock=lambda: datetime.now(UTC) + timedelta(hours=2)
        )
        assert result.failures == 0
        assert not await storage.exists(f"t/{a}/attachments/{ready_a}")
        assert not await storage.exists(f"t/{a}/attachments/{pending_a}.upload")
        assert not await storage.exists(logo_a)
    # Tenant lain tak terpengaruh (lampiran, logo, baris).
    with tenant_context(b):
        assert await storage.exists(f"t/{b}/attachments/{ready_b}")
        assert await storage.exists(logo_b)
    async with scope(factory, b, user) as s:
        assert (
            await s.scalars(select(Attachment).where(Attachment.id == ready_b))
        ).one().status == "ready"


async def test_purge_company_without_attachments_still_works(
    factory: Factory, admin_engine: AsyncEngine, company_delete_grant: None
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    company = await make_company(factory, tenant, user)
    await _delete_company(factory, tenant, user, company)
    await _purge(factory, tenant, user, "companies", company)
    async with scope(factory, tenant, user) as s:
        assert (await s.scalars(select(Company).where(Company.id == company))).first() is None


async def test_purge_fails_closed_when_model_has_attachments_but_no_mapping(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    assert not hasattr(RecycleDoc, "__attachment_parent__")
    async with scope(factory, tenant, user) as s:
        doc = await RecycleDocRepository(s).create({"code": "D1"})
        doc_id = doc.id
        s.add(
            Attachment(
                tenant_id=tenant,
                parent_model="x.doc",
                parent_id=doc_id,
                storage_key=f"t/{tenant}/attachments/{uuid7()}",
                filename="a.pdf",
                size_bytes=10,
                uploaded_by=user,
                status="ready",
                content_type="application/pdf",
                sha256="0" * 64,
            )
        )
    async with scope(factory, tenant, user) as s:
        repo = RecycleDocRepository(s)
        row = await repo.get(doc_id)
        assert row is not None
        await repo.soft_delete(doc_id, expected_version=row.version)
    with pytest.raises(PurgeAttachmentsUnmapped):
        await _purge(factory, tenant, user, "rls_test_recycle_docs", doc_id)
    async with scope(factory, tenant, user) as s:  # data utuh: record & lampiran tak berubah
        assert (await s.scalars(select(RecycleDoc).where(RecycleDoc.id == doc_id))).first()
        att = (await s.scalars(select(Attachment).where(Attachment.parent_id == doc_id))).one()
        assert att.status == "ready"
