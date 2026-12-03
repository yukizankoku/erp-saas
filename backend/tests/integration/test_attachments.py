"""Integrasi lampiran pada skema hasil migrasi, lewat role aplikasi (RLS aktif, tanpa DELETE)."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import httpx
import pytest
from alembic import command
from fastapi import FastAPI
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.adapters.storage import MemoryStorage, UrlSigner
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.ids import uuid7
from app.core.ports.providers import get_storage
from app.core.tenancy.context import tenant_context
from app.framework.attachments import router as att_router
from app.framework.attachments.access import ParentAccessRegistry
from app.framework.attachments.errors import (
    AttachmentRejected,
    FileTooLarge,
    NotPending,
    ParentForbidden,
    QuotaExceeded,
    TypeNotAllowed,
)
from app.framework.attachments.models import Attachment
from app.framework.attachments.repository import AttachmentRepository
from app.framework.attachments.service import (
    AttachmentService,
    restore_for_parent,
    soft_delete_for_parent,
)
from app.framework.errors import RecordNotFound, register_record_error_handlers
from app.modules.org.attachments import PARENT_MODEL, CompanyAttachmentAccess
from app.modules.org.schemas import CompanyCreate
from app.modules.org.services import CompanyService, create_tenant
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.test_rls_meta import _alembic_config

Factory = async_sessionmaker[AsyncSession]
PDF = b"%PDF-1.7\n" + b"x" * 100
HTML = b"<!DOCTYPE html><html><script>alert(1)</script></html>"


@pytest.fixture(scope="session")
def att_tables(database_url: str, rls_tables: None) -> Iterator[None]:
    def upgrade(connection: Connection) -> None:
        command.upgrade(_alembic_config(connection), "head")

    async def setup() -> None:
        engine = create_async_engine(database_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(upgrade)
                await conn.execute(text(f"GRANT SELECT ON tenants TO {APP_TEST_ROLE}"))
                await conn.execute(
                    text(
                        f"GRANT SELECT, INSERT, UPDATE ON companies, attachments TO {APP_TEST_ROLE}"
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(setup())
    yield


@pytest.fixture
def factory(session_factory: Factory, att_tables: None) -> Factory:
    return session_factory


@pytest.fixture
def registry() -> ParentAccessRegistry:
    reg = ParentAccessRegistry()
    reg.register(PARENT_MODEL, CompanyAttachmentAccess())
    return reg


@pytest.fixture
def storage() -> MemoryStorage:
    return MemoryStorage(UrlSigner("test-secret-not-real"))


def settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


async def new_tenant(admin: AsyncEngine) -> UUID:
    async with AsyncSession(admin) as session:
        tenant = await create_tenant(session, name="T", slug=f"t-{uuid7().hex}")
        tenant_id = tenant.id
        await session.commit()
        return tenant_id


@asynccontextmanager
async def scope(factory: Factory, tenant: UUID, user: UUID) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        with tenant_context(tenant, user_id=user):
            yield session
            await session.commit()


def svc(
    session: AsyncSession, storage: MemoryStorage, registry: ParentAccessRegistry, **kw: Any
) -> AttachmentService:
    return AttachmentService(session, storage, settings(**kw), registry)


async def make_company(factory: Factory, tenant: UUID, user: UUID) -> UUID:
    async with scope(factory, tenant, user) as s:
        company = await CompanyService(s).create(CompanyCreate(code="HQ", legal_name="PT Contoh"))
        return company.id


async def upload(
    factory: Factory,
    storage: MemoryStorage,
    registry: ParentAccessRegistry,
    tenant: UUID,
    user: UUID,
    parent: UUID,
    data: bytes = PDF,
    filename: str = "laporan.pdf",
    declared: int | None = None,
) -> UUID:
    """request_upload → PUT langsung ke storage (simulasi klien) → id lampiran."""
    async with scope(factory, tenant, user) as s:
        ticket = await svc(s, storage, registry).request_upload(
            PARENT_MODEL, parent, filename, declared if declared is not None else len(data)
        )
        attachment_id, key = ticket.attachment.id, ticket.attachment.storage_key
    with tenant_context(tenant):
        await storage.put(key, data, "application/octet-stream")
    return attachment_id


async def test_happy_path_upload_confirm_list_download(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    att_id = await upload(factory, storage, registry, tenant, user, parent, filename="../Lap é.pdf")
    async with scope(factory, tenant, user) as s:
        att = await svc(s, storage, registry).confirm_upload(att_id)
        assert att.status == "ready" and att.content_type == "application/pdf"
        assert att.size_bytes == len(PDF) and att.filename == "Lap é.pdf"
        assert att.sha256 is not None and len(att.sha256) == 64 and att.uploaded_by == user
    async with scope(factory, tenant, user) as s:
        service = svc(s, storage, registry)
        assert [a.id for a in (await service.list_for_parent(PARENT_MODEL, parent)).items] == [
            att_id
        ]
        link = await service.download_url(att_id)
    assert link.url.method == "GET"
    assert "rh=" in link.url.url  # header respons (attachment + nosniff) ikut ditandatangani


async def test_download_headers_always_attachment_and_nosniff(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    att_id = await upload(factory, storage, registry, tenant, user, parent, filename='x".pdf')
    async with scope(factory, tenant, user) as s:
        service = svc(s, storage, registry)
        await service.confirm_upload(att_id)
        captured: dict[str, Any] = {}
        original = storage.presigned_download_url

        async def spy(key: str, expires_in: int, **kw: Any) -> Any:
            captured.update(kw["response_headers"])
            return await original(key, expires_in, **kw)

        storage.presigned_download_url = spy  # type: ignore[method-assign]
        await service.download_url(att_id)
    assert captured["Content-Disposition"].startswith("attachment;")
    assert captured["X-Content-Type-Options"] == "nosniff"
    assert captured["Content-Type"] == "application/octet-stream"


async def test_other_tenant_and_user_cannot_download(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    a, b, user = await new_tenant(admin_engine), await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, a, user)
    att_id = await upload(factory, storage, registry, a, user, parent)
    async with scope(factory, a, user) as s:
        await svc(s, storage, registry).confirm_upload(att_id)
    async with scope(factory, b, uuid7()) as s:
        service = svc(s, storage, registry)
        with pytest.raises(RecordNotFound):
            await service.download_url(att_id)
        with pytest.raises(RecordNotFound):
            await service.confirm_upload(att_id)
        with pytest.raises(RecordNotFound):  # induk milik tenant lain = tak ada
            await service.list_for_parent(PARENT_MODEL, parent)
        with pytest.raises(RecordNotFound):
            await service.request_upload(PARENT_MODEL, parent, "x.pdf", 10)
    # RLS (lapis 2): tanpa filter aplikasi pun baris tenant lain tak terlihat.
    async with factory() as raw:
        with tenant_context(b):
            await raw.execute(text("SELECT 1"))  # transaksi terikat ke tenant b
            assert (await raw.execute(text("SELECT count(*) FROM attachments"))).scalar_one() == 0
            await raw.rollback()
    # Pengguna lain di tenant yang sama ditolak oleh checker (di sini: checker yang menolak).
    deny = ParentAccessRegistry()

    class Deny:
        async def check(self, session: Any, parent_id: UUID, action: str) -> None:
            raise ParentForbidden()

    deny.register(PARENT_MODEL, Deny())
    async with scope(factory, a, uuid7()) as s:
        with pytest.raises(ParentForbidden):
            await svc(s, storage, deny).download_url(att_id)


async def test_unregistered_parent_model_denied(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    async with scope(factory, tenant, user) as s:
        with pytest.raises(ParentForbidden):
            await svc(s, storage, registry).request_upload("sales.order", uuid7(), "a.pdf", 10)
        with pytest.raises(ParentForbidden):
            await svc(s, storage, registry).list_for_parent("sales.order", uuid7())


async def test_per_file_limit_and_quota(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, other, user = await new_tenant(admin_engine), await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    other_parent = await make_company(factory, other, user)
    limits = {"attachment_max_bytes": 1000, "attachment_tenant_quota_bytes": 1500}
    async with scope(factory, tenant, user) as s:
        service = svc(s, storage, registry, **limits)
        with pytest.raises(FileTooLarge):
            await service.request_upload(PARENT_MODEL, parent, "big.pdf", 1001)
        await service.request_upload(PARENT_MODEL, parent, "a.pdf", 1000)  # pending dihitung
        with pytest.raises(QuotaExceeded) as exc:
            await service.request_upload(PARENT_MODEL, parent, "b.pdf", 501)
        assert exc.value.code == "attachment.quota_exceeded"
        await service.request_upload(PARENT_MODEL, parent, "c.pdf", 500)  # pas di batas
    async with scope(factory, other, user) as s:  # kuota per tenant, bukan global
        await svc(s, storage, registry, **limits).request_upload(
            PARENT_MODEL, other_parent, "a.pdf", 1000
        )


async def test_expired_pending_does_not_count_and_cannot_confirm(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    att_id = await upload(factory, storage, registry, tenant, user, parent)
    async with admin_engine.begin() as conn:  # umurkan baris pending (role owner)
        await conn.execute(
            text("UPDATE attachments SET created_at = now() - interval '2 hours' WHERE id = :i"),
            {"i": att_id},
        )
    limits = {"attachment_tenant_quota_bytes": len(PDF)}
    async with scope(factory, tenant, user) as s:
        service = svc(s, storage, registry, **limits)
        await service.request_upload(PARENT_MODEL, parent, "baru.pdf", len(PDF))  # kuota bebas
        with pytest.raises(NotPending):
            await service.confirm_upload(att_id)
    async with scope(factory, tenant, user) as s:
        row = await s.get(Attachment, att_id)
        assert row is not None and row.status == "rejected" and row.reject_reason == "expired"


@pytest.mark.parametrize(
    ("data", "filename", "error"),
    [
        (HTML, "laporan.pdf", TypeNotAllowed),  # spoof ekstensi: .pdf berisi HTML
        (b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>', "x.png", TypeNotAllowed),
        (b"MZ\x90\x00binary", "x.pdf", TypeNotAllowed),
    ],
)
async def test_confirm_rejects_spoofed_html_svg_and_deletes_object(
    factory: Factory,
    admin_engine: AsyncEngine,
    storage: MemoryStorage,
    registry: Any,
    data: bytes,
    filename: str,
    error: type[Exception],
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    att_id = await upload(factory, storage, registry, tenant, user, parent, data, filename)
    async with scope(factory, tenant, user) as s:
        with pytest.raises(error):
            await svc(s, storage, registry).confirm_upload(att_id)
    async with scope(factory, tenant, user) as s:
        row = await s.get(Attachment, att_id)
        assert row is not None and row.status == "rejected"
        assert row.reject_reason == "type_not_allowed"
        with tenant_context(tenant):
            assert not await storage.exists(row.storage_key)  # objek dihapus
        service = svc(s, storage, registry)
        with pytest.raises(AttachmentRejected):
            await service.confirm_upload(att_id)
        with pytest.raises(RecordNotFound):  # tak pernah bisa diunduh / terdaftar
            await service.download_url(att_id)
        assert (await service.list_for_parent(PARENT_MODEL, parent)).items == []


async def test_confirm_size_mismatch_and_missing_object(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    # Ukuran dideklarasikan 10 tetapi objek nyata lebih besar.
    liar = await upload(factory, storage, registry, tenant, user, parent, declared=10)
    async with scope(factory, tenant, user) as s:
        with pytest.raises(AttachmentRejected):
            await svc(s, storage, registry).confirm_upload(liar)
    # Objek belum diunggah: tetap pending, dapat dikonfirmasi lagi nanti.
    async with scope(factory, tenant, user) as s:
        ticket = await svc(s, storage, registry).request_upload(PARENT_MODEL, parent, "a.pdf", 5)
        pending = ticket.attachment.id
    async with scope(factory, tenant, user) as s:
        with pytest.raises(NotPending):
            await svc(s, storage, registry).confirm_upload(pending)
    # Objek lebih besar dari batas per berkas.
    big = await upload(factory, storage, registry, tenant, user, parent, PDF)
    async with scope(factory, tenant, user) as s:
        with pytest.raises(FileTooLarge):
            await svc(s, storage, registry, attachment_max_bytes=50).confirm_upload(big)


async def test_confirm_is_idempotent(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    att_id = await upload(factory, storage, registry, tenant, user, parent)
    for _ in range(2):
        async with scope(factory, tenant, user) as s:
            assert (await svc(s, storage, registry).confirm_upload(att_id)).status == "ready"


async def test_reput_via_upload_url_after_confirm_cannot_swap_content(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    """Regresi: URL PUT masih valid setelah konfirmasi; objek final tak boleh bisa ditimpa."""
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    async with scope(factory, tenant, user) as s:
        ticket = await svc(s, storage, registry).request_upload(
            PARENT_MODEL, parent, "a.pdf", len(PDF)
        )
        att_id, upload_key = ticket.attachment.id, ticket.attachment.storage_key
    with tenant_context(tenant):
        await storage.put(upload_key, PDF, "application/octet-stream")
    async with scope(factory, tenant, user) as s:
        att = await svc(s, storage, registry).confirm_upload(att_id)
        final_key = att.storage_key
    assert final_key != upload_key
    swapped = HTML.ljust(len(PDF), b" ")
    with tenant_context(tenant):
        assert not await storage.exists(upload_key)  # kunci unggahan dibuang
        await storage.put(upload_key, swapped, "application/octet-stream")  # re-PUT penyerang
        assert await storage.get(final_key) == PDF  # isi tervalidasi tetap
    async with scope(factory, tenant, user) as s:
        link = await svc(s, storage, registry).download_url(att_id)
    assert link.url.url.startswith(f"/_local-storage/{final_key}?")


async def test_parent_soft_delete_hides_and_restore_brings_back(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    att_id = await upload(factory, storage, registry, tenant, user, parent)
    async with scope(factory, tenant, user) as s:
        await svc(s, storage, registry).confirm_upload(att_id)
    async with scope(factory, tenant, user) as s:
        batch = await soft_delete_for_parent(s, PARENT_MODEL, parent)
    async with scope(factory, tenant, user) as s:
        service = svc(s, storage, registry)
        assert await service.attachments.get(att_id) is None
        with pytest.raises(RecordNotFound):
            await service.download_url(att_id)
        assert (await service.attachments.list_for_parent(PARENT_MODEL, parent)).items == []
        # Tidak dihitung kuota saat tersembunyi.
        assert await service.attachments.used_bytes(pending_ttl_seconds=3600) == 0
    async with scope(factory, tenant, user) as s:
        await restore_for_parent(s, PARENT_MODEL, parent, uuid7())  # batch lain: tak berpengaruh
        assert await AttachmentRepository(s).get(att_id) is None
    async with scope(factory, tenant, user) as s:
        await restore_for_parent(s, PARENT_MODEL, parent, batch)
    async with scope(factory, tenant, user) as s:
        restored = await s.get(Attachment, att_id)
        assert restored is not None and restored.deleted_at is None and restored.version == 4


async def test_parent_soft_delete_does_not_touch_other_tenants_or_parents(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    a, b, user = await new_tenant(admin_engine), await new_tenant(admin_engine), uuid7()
    pa = await make_company(factory, a, user)
    ids = []
    for _ in range(2):
        ids.append(await upload(factory, storage, registry, a, user, pa))
    async with scope(factory, b, user) as s:
        await soft_delete_for_parent(s, PARENT_MODEL, pa)  # tenant b memakai id induk milik a
    async with scope(factory, a, user) as s:
        rows = [await AttachmentRepository(s).get(i) for i in ids]
        assert all(r is not None and r.deleted_at is None for r in rows)


async def test_runtime_role_cannot_delete_attachments(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    async with factory() as s:
        with pytest.raises(DBAPIError):
            await s.execute(text("DELETE FROM attachments"))


async def test_db_constraints(factory: Factory, admin_engine: AsyncEngine) -> None:
    tenant = await new_tenant(admin_engine)
    async with admin_engine.begin() as conn:
        with pytest.raises(DBAPIError):  # 'ready' tanpa content_type/sha256
            await conn.execute(
                text(
                    "INSERT INTO attachments (id, tenant_id, parent_model, parent_id, storage_key, "
                    "filename, size_bytes, uploaded_by, status) VALUES (:i, :t, 'm', :i, 'k', 'f', "
                    "1, :i, 'ready')"
                ),
                {"i": uuid7(), "t": tenant},
            )


# --- Router (HTTP) -----------------------------------------------------------------------------


@pytest.fixture
def app(factory: Factory, storage: MemoryStorage, registry: ParentAccessRegistry) -> FastAPI:
    app = FastAPI()
    register_record_error_handlers(app)
    app.include_router(att_router.router, prefix="/api/v1")

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = session_dep
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_settings] = lambda: settings()
    app.dependency_overrides[att_router.get_parent_access] = lambda: registry
    return app


async def test_router_denies_without_tenant_scope(app: FastAPI) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/api/v1/attachments/uploads",
            json={
                "parent_model": PARENT_MODEL,
                "parent_id": str(uuid7()),
                "filename": "a.pdf",
                "size_bytes": 3,
            },
        )
    assert r.status_code == 403 and r.json()["code"] == "attachment.parent_forbidden"


async def test_router_flow_and_errors(
    app: FastAPI, factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)

    async def scope_dep() -> AsyncIterator[None]:
        with tenant_context(tenant, user_id=user):
            yield

    app.dependency_overrides[att_router.get_tenant_scope] = scope_dep
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        body = {
            "parent_model": PARENT_MODEL,
            "parent_id": str(parent),
            "filename": "a.pdf",
            "size_bytes": len(PDF),
        }
        r = await c.post("/api/v1/attachments/uploads", json=body)
        assert r.status_code == 201, r.text
        data = r.json()
        att_id = data["attachment"]["id"]
        assert data["upload"]["method"] == "PUT" and "storage_key" not in data["attachment"]
        # tanpa objek di storage → 409
        assert (await c.post(f"/api/v1/attachments/{att_id}/confirm")).status_code == 409
        with tenant_context(tenant):
            key = f"t/{tenant}/attachments/{att_id}.upload"  # kunci unggahan sementara
            await storage.put(key, PDF, "application/octet-stream")
        r = await c.post(f"/api/v1/attachments/{att_id}/confirm")
        assert r.status_code == 200 and r.json()["content_type"] == "application/pdf"
        r = await c.get(
            "/api/v1/attachments", params={"parent_model": PARENT_MODEL, "parent_id": str(parent)}
        )
        assert [a["id"] for a in r.json()] == [att_id]
        r = await c.get(f"/api/v1/attachments/{att_id}/download-url")
        assert r.status_code == 200 and r.json()["filename"] == "a.pdf"
        # model induk tak terdaftar → 403; ukuran berlebih → 413
        r = await c.post("/api/v1/attachments/uploads", json={**body, "parent_model": "x.y"})
        assert r.status_code == 403
        r = await c.post("/api/v1/attachments/uploads", json={**body, "size_bytes": 10**10})
        assert r.status_code == 413 and r.json()["code"] == "attachment.too_large"
        r = await c.post("/api/v1/attachments/uploads", json={**body, "tenant_id": str(uuid7())})
        assert r.status_code == 422  # field sistem tak diterima dari klien
