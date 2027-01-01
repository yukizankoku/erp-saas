"""Logo company lama yang diganti/dikosongkan dijadwalkan ke GC lampiran (#157)."""
# ruff: noqa: F811

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.adapters.storage import LocalFileStorage, UrlSigner
from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.attachments.gc import gc_pending_attachments
from app.framework.attachments.models import Attachment
from app.framework.errors import InvalidInput, VersionConflict
from app.modules.org.models import Company
from app.modules.org.schemas import CompanyCreate, CompanyUpdate
from app.modules.org.services import CompanyService
from tests.integration.test_attachments import (  # noqa: F401  (fixture & helper dipakai ulang)
    CountingStorage,
    att_tables,
    factory,
    make_company,
    new_tenant,
    scope,
    settings,
)

Factory = async_sessionmaker[AsyncSession]
PNG = b"\x89PNG\r\n\x1a\npng"


async def _set_logo_via_service(
    factory: Factory,
    tenant: UUID,
    user: UUID,
    company: UUID,
    key: str | None,
    *,
    version: int | None = None,
    storage: CountingStorage | None = None,
) -> Company:
    async with factory() as session:
        with tenant_context(tenant, user_id=user, scope=DataScope(all=True)):
            if storage is None:  # objek logo valid disiapkan otomatis
                storage = CountingStorage()
                if key is not None:
                    await storage.put(key, PNG, "image/png")
            svc = CompanyService(session, lambda: storage)
            row = await svc.get(company)
            updated = await svc.update(
                company,
                CompanyUpdate(logo_key=key),
                expected_version=row.version if version is None else version,
            )
            await session.commit()
            return updated


async def _gc_rows(factory: Factory, tenant: UUID, user: UUID, company: UUID) -> list[Attachment]:
    async with scope(factory, tenant, user) as s:
        return list(
            (await s.scalars(select(Attachment).where(Attachment.parent_id == company))).all()
        )


async def test_replacing_logo_schedules_old_key_and_gc_deletes_it(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    storage = CountingStorage()
    tenant, user = await new_tenant(admin_engine), uuid7()
    company = await make_company(factory, tenant, user)
    first, second = f"t/{tenant}/logos/{company}/a.png", f"t/{tenant}/logos/{company}/b.png"
    with tenant_context(tenant):
        await storage.put(first, PNG, "image/png")
        await storage.put(second, PNG, "image/png")

    await _set_logo_via_service(factory, tenant, user, company, first)
    assert await _gc_rows(factory, tenant, user, company) == []  # logo pertama: tak ada yang lama

    await _set_logo_via_service(factory, tenant, user, company, first)  # nilai sama
    assert await _gc_rows(factory, tenant, user, company) == []

    await _set_logo_via_service(factory, tenant, user, company, second)
    rows = await _gc_rows(factory, tenant, user, company)
    assert [(r.storage_key, r.status, r.reject_reason) for r in rows] == [
        (first, "rejected", "replaced")
    ]
    assert rows[0].deleted_at is not None and rows[0].parent_model == "org.company"

    with tenant_context(tenant):
        assert await storage.exists(first)  # belum dihapus sebelum GC
        result = await gc_pending_attachments(
            factory, storage, settings(), clock=lambda: datetime.now(UTC) + timedelta(hours=2)
        )
        assert result.failures == 0
        assert not await storage.exists(first)
        assert await storage.exists(second)  # logo aktif tak tersentuh

    # Kunci yang sudah dijadwalkan GC tak boleh dipasang lagi.
    with pytest.raises(InvalidInput):
        await _set_logo_via_service(factory, tenant, user, company, first)

    # Mengosongkan logo juga menjadwalkan kunci lama.
    await _set_logo_via_service(factory, tenant, user, company, None)
    keys = {r.storage_key for r in await _gc_rows(factory, tenant, user, company)}
    assert keys == {first, second}


async def test_update_without_logo_or_conflict_schedules_nothing(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    company = await make_company(factory, tenant, user)
    key = f"t/{tenant}/logos/{company}/a.png"
    updated = await _set_logo_via_service(factory, tenant, user, company, key)

    # Field lain saja → logo tetap, tak ada penjadwalan.
    async with factory() as session:
        with tenant_context(tenant, user_id=user, scope=DataScope(all=True)):
            await CompanyService(session).update(
                company, CompanyUpdate(legal_name="PT Baru"), expected_version=updated.version
            )
            await session.commit()
    assert await _gc_rows(factory, tenant, user, company) == []

    # Versi basi → 409 dan tak ada penjadwalan.
    with pytest.raises(VersionConflict):
        await _set_logo_via_service(factory, tenant, user, company, None, version=updated.version)
    assert await _gc_rows(factory, tenant, user, company) == []


async def test_replaced_key_still_referenced_or_foreign_is_not_scheduled(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    company = await make_company(factory, tenant, user)
    async with scope(factory, tenant, user) as s:
        other = (await CompanyService(s).create(CompanyCreate(code="OT", legal_name="PT Lain"))).id
    shared = f"t/{tenant}/logos/{company}/shared.png"
    legacy = f"t/{tenant}/legacy/logo.png"  # nilai lama di luar prefiks (data sebelum #125)
    async with scope(factory, tenant, user) as s:
        (await s.scalars(select(Company).where(Company.id == company))).one().logo_key = shared
        (await s.scalars(select(Company).where(Company.id == other))).one().logo_key = shared

    # Masih dipakai company hidup lain → dilewati.
    await _set_logo_via_service(factory, tenant, user, company, None)
    assert await _gc_rows(factory, tenant, user, company) == []

    # Kunci lama di luar prefiks kolom → dilewati (tak pernah menghapus objek asing).
    async with scope(factory, tenant, user) as s:
        (await s.scalars(select(Company).where(Company.id == company))).one().logo_key = legacy
    await _set_logo_via_service(factory, tenant, user, company, None)
    assert await _gc_rows(factory, tenant, user, company) == []


async def test_gc_deletes_only_abandoned_logo_uploads(
    factory: Factory, admin_engine: AsyncEngine, tmp_path: Path
) -> None:
    """#247: logo yang di-PUT tapi tak dipasang dihapus setelah tiketnya kedaluwarsa."""
    storage = LocalFileStorage(tmp_path, UrlSigner("test-secret-not-real"))
    tenant, other, user = await new_tenant(admin_engine), await new_tenant(admin_engine), uuid7()
    company = await make_company(factory, tenant, user)
    other_company = await make_company(factory, other, user)

    async def ticket(tid: UUID, cid: UUID) -> str:
        async with factory() as session:
            with tenant_context(tid, user_id=user, scope=DataScope(all=True)):
                service = CompanyService(session, lambda: storage)
                key, _ = await service.request_logo_upload(cid, "image/png", len(PNG), settings())
                await storage.put(key, PNG, "image/png")
                await session.commit()
                return key

    async def install(key: str) -> None:
        await _set_logo_via_service(
            factory,
            tenant,
            user,
            company,
            key,
            storage=storage,  # type: ignore[arg-type]
        )

    installed, abandoned = await ticket(tenant, company), await ticket(tenant, company)
    foreign = await ticket(other, other_company)
    await install(installed)

    def later() -> datetime:
        return datetime.now(UTC) + timedelta(hours=2)

    with tenant_context(tenant):
        await gc_pending_attachments(factory, storage, settings())  # tiket masih berlaku
        assert await storage.exists(abandoned)
        result = await gc_pending_attachments(factory, storage, settings(), clock=later)
        assert result.failures == 0
        assert not await storage.exists(abandoned)
        assert await storage.exists(installed)
    with tenant_context(other):
        assert await storage.exists(foreign)

    # Objek yang muncul lagi dengan tiket kedaluwarsa tak bisa dipasang.
    with tenant_context(tenant):
        await storage.put(abandoned, PNG, "image/png")
    with pytest.raises(InvalidInput):
        await install(abandoned)

    # Sabuk pengaman: kunci yang masih dirujuk company tak dihapus sekalipun tiketnya tersisa.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE attachments SET external_key = :k, objects_deleted_at = NULL "
                "WHERE tenant_id = :t AND external_key = :old"
            ),
            {"k": installed, "t": tenant, "old": abandoned},
        )
    with tenant_context(tenant):
        await gc_pending_attachments(factory, storage, settings(), clock=later)
        assert await storage.exists(installed)
