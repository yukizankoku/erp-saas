"""Integrasi lampiran pada skema hasil migrasi, lewat role aplikasi (RLS aktif, tanpa DELETE)."""

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Connection, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.adapters.storage import LocalFileStorage, MemoryStorage, UrlSigner
from app.core.config import Settings
from app.core.ids import uuid7
from app.core.ports.jobs import job_handlers
from app.core.ports.storage import tenant_key
from app.core.tenancy.context import require_tenant_id, tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.attachments.access import ParentAccessRegistry
from app.framework.attachments.errors import (
    AttachmentRejected,
    FileTooLarge,
    NotPending,
    ParentForbidden,
    PendingLimitExceeded,
    TypeNotAllowed,
    UploadRateLimited,
)
from app.framework.attachments.gc import JOB_NAME as GC_JOB
from app.framework.attachments.gc import (
    GcResult,
    enqueue_gc_for_active_tenants,
    gc_pending_attachments,
)
from app.framework.attachments.models import Attachment
from app.framework.attachments.repository import AttachmentRepository
from app.framework.attachments.service import (
    AttachmentService,
    restore_for_parent,
    soft_delete_for_parent,
)
from app.framework.errors import PlanLimitExceeded, RecordNotFound
from app.modules.org.attachments import PARENT_MODEL, CompanyAttachmentAccess
from app.modules.org.schemas import CompanyCreate
from app.modules.org.services import CompanyService, create_tenant
from tests.integration.conftest import APP_TEST_ROLE, unlimited_plan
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
        await unlimited_plan(session, tenant_id)
        await session.commit()
        return tenant_id


@asynccontextmanager
async def scope(factory: Factory, tenant: UUID, user: UUID) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        with tenant_context(tenant, user_id=user):
            yield session
            await session.commit()


@dataclass(frozen=True)
class FakeCaller:
    permissions: frozenset[str] = frozenset({"org.company.view", "org.company.edit"})
    scope: DataScope = field(default_factory=lambda: DataScope(all=True))


@dataclass(frozen=True)
class FakeEntitlements:
    """Kuota lampiran paket tetap (`None` = tanpa batas); jalur paket nyata diuji terpisah."""

    quota: int | None = None

    async def limit(self, key: str) -> int | None:
        assert key == "attachment_bytes"
        return self.quota


def svc(
    session: AsyncSession,
    storage: MemoryStorage,
    registry: ParentAccessRegistry,
    caller: FakeCaller | None = None,
    *,
    quota: int | None = None,
    **kw: Any,
) -> AttachmentService:
    return AttachmentService(
        session,
        storage,
        settings(**kw),
        caller or FakeCaller(),
        registry,
        entitlements=FakeEntitlements(quota),  # type: ignore[arg-type]
    )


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
        async def check(self, session: Any, parent_id: UUID, action: str, caller: Any) -> None:
            raise ParentForbidden()

    deny.register(PARENT_MODEL, Deny())
    async with scope(factory, a, uuid7()) as s:
        # Jalur attachment_id: ditolak checker = 404 (sama dengan tak ada, tanpa oracle).
        with pytest.raises(RecordNotFound):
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
    limits: dict[str, Any] = {"attachment_max_bytes": 1000, "quota": 1500}
    async with scope(factory, tenant, user) as s:
        service = svc(s, storage, registry, **limits)
        with pytest.raises(FileTooLarge):
            await service.request_upload(PARENT_MODEL, parent, "big.pdf", 1001)
        await service.request_upload(PARENT_MODEL, parent, "a.pdf", 1000)  # pending dihitung
        with pytest.raises(PlanLimitExceeded) as exc:
            await service.request_upload(PARENT_MODEL, parent, "b.pdf", 501)
        assert exc.value.code == "plan.limit_exceeded" and exc.value.status_code == 409
        assert exc.value.details == {"key": "attachment_bytes", "limit": 1500, "current": 1000}
        await service.request_upload(PARENT_MODEL, parent, "c.pdf", 500)  # pas di batas
    async with scope(factory, other, user) as s:  # kuota per tenant, bukan global
        await svc(s, storage, registry, **limits).request_upload(
            PARENT_MODEL, other_parent, "a.pdf", 1000
        )


async def test_pending_limit_per_user(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    """#213: satu pengguna tak bisa memesan kuota tenant lewat unggahan yang tak diselesaikan."""
    tenant, user, colleague = await new_tenant(admin_engine), uuid7(), uuid7()
    parent = await make_company(factory, tenant, user)
    size = len(PDF)
    limits: dict[str, Any] = {"attachment_max_bytes": size}  # batas pending = 2 x size

    async def request(who: UUID, n: int = size) -> tuple[UUID, str]:
        async with scope(factory, tenant, who) as s:
            t = await svc(s, storage, registry, **limits).request_upload(
                PARENT_MODEL, parent, "a.pdf", n
            )
            return t.attachment.id, t.attachment.storage_key

    first, key = await request(user)
    second, _ = await request(user)  # pas di batas
    with pytest.raises(PendingLimitExceeded) as exc:
        await request(user, 1)
    assert exc.value.code == "attachment.pending_limit" and exc.value.status_code == 409
    await request(colleague)  # batas per pengguna

    with tenant_context(tenant):  # unggahan selesai membebaskan jatah
        await storage.put(key, PDF, "application/octet-stream")
    async with scope(factory, tenant, user) as s:
        await svc(s, storage, registry, **limits).confirm_upload(first)
    await request(user)
    with pytest.raises(PendingLimitExceeded):
        await request(user, 1)

    async with admin_engine.begin() as conn:  # pending kedaluwarsa tak dihitung
        await conn.execute(
            text("UPDATE attachments SET created_at = now() - interval '2 hours' WHERE id = :i"),
            {"i": second},
        )
    await request(user)


async def test_pending_count_limit_per_user(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    async with scope(factory, tenant, user) as s:
        service = svc(s, storage, registry, attachment_pending_max_count_per_user=3)
        for _ in range(3):
            await service.request_upload(PARENT_MODEL, parent, "a.pdf", 1)
        with pytest.raises(PendingLimitExceeded):
            await service.request_upload(PARENT_MODEL, parent, "a.pdf", 1)


async def test_upload_rate_limit_counts_every_ticket_of_the_user(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    """#229: tiket yang sudah selesai/ditolak tetap dihitung; pengguna lain tak terdampak."""
    tenant, user, colleague = await new_tenant(admin_engine), uuid7(), uuid7()
    parent = await make_company(factory, tenant, user)

    async def request(who: UUID) -> UUID:
        async with scope(factory, tenant, who) as s:
            service = svc(s, storage, registry, attachment_uploads_per_minute_per_user=3)
            return (
                await service.request_upload(PARENT_MODEL, parent, "a.pdf", len(PDF))
            ).attachment.id

    done, rejected = await request(user), await request(user)
    async with admin_engine.begin() as conn:
        for id, status in ((done, "ready"), (rejected, "rejected")):
            await conn.execute(
                text(
                    "UPDATE attachments SET status = :s, content_type = 'application/pdf', "
                    "sha256 = repeat('0', 64) WHERE id = :i"
                ),
                {"s": status, "i": id},
            )
    results = await asyncio.gather(*(request(user) for _ in range(3)), return_exceptions=True)
    limited = [r for r in results if isinstance(r, UploadRateLimited)]
    assert len(limited) == 2 and limited[0].status_code == 429 and limited[0].retry_after == 60

    async with scope(factory, tenant, colleague) as s:  # jadwal hapus objek bukan tiket
        keys = tuple(tenant_key("logos", f"{n}.png") for n in range(3))
        await AttachmentRepository(s).schedule_storage_keys(
            PARENT_MODEL, parent, keys, reason="replaced"
        )
    await request(colleague)

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE attachments SET created_at = now() - interval '61 seconds' "
                "WHERE uploaded_by = :u"
            ),
            {"u": user},
        )
    await request(user)


async def test_abandoned_ticket_frees_the_user_after_fifteen_minutes(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    limits: dict[str, Any] = {
        "attachment_max_bytes": 100,
        "attachment_pending_max_files_per_user": 1,
    }

    async def request() -> UUID:
        async with scope(factory, tenant, user) as s:
            ticket = await svc(s, storage, registry, **limits).request_upload(
                PARENT_MODEL, parent, "a.pdf", 100
            )
            return ticket.attachment.id

    abandoned = await request()
    for minutes, allowed in ((14, False), (16, True)):
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE attachments SET created_at = now() - make_interval(mins => :m) "
                    "WHERE id = :i"
                ),
                {"m": minutes, "i": abandoned},
            )
        if allowed:
            await request()
        else:
            with pytest.raises(PendingLimitExceeded):
                await request()


def test_pending_ttl_must_outlive_the_upload_url() -> None:
    with pytest.raises(ValueError, match="attachment_pending_ttl_seconds"):
        settings(attachment_pending_ttl_seconds=359)
    assert settings(attachment_pending_ttl_seconds=360).attachment_pending_ttl_seconds == 360


async def test_parallel_requests_cannot_exceed_pending_limit(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)

    async def request() -> None:
        async with scope(factory, tenant, user) as s:
            await svc(s, storage, registry, attachment_max_bytes=100).request_upload(
                PARENT_MODEL, parent, "a.pdf", 100
            )

    results = await asyncio.gather(*(request() for _ in range(5)), return_exceptions=True)
    assert sum(r is None for r in results) == 2
    assert sum(isinstance(r, PendingLimitExceeded) for r in results) == 3


async def test_quota_comes_from_the_tenant_plan(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    """ADR 0020 tugas 3: kuota = `attachment_bytes` paket efektif (override ikut); tanpa baris
    paket → fail-closed (batas 0); paket tanpa batas tidak menghitung pemakaian."""
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)

    def real(session: AsyncSession) -> AttachmentService:
        return AttachmentService(session, storage, settings(), FakeCaller(), registry)

    async def set_plan(code: str, overrides: str) -> None:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO tenant_plans (tenant_id, plan_code, status, overrides) "
                    "VALUES (:t, :c, 'active', CAST(:o AS jsonb)) ON CONFLICT (tenant_id) "
                    "DO UPDATE SET plan_code = excluded.plan_code, overrides = excluded.overrides"
                ),
                {"t": tenant, "c": code, "o": overrides},
            )

    async with admin_engine.begin() as conn:  # fixture memberi paket tanpa batas: hapus
        await conn.execute(text("DELETE FROM tenant_plans WHERE tenant_id = :t"), {"t": tenant})
    async with scope(factory, tenant, user) as s:
        with pytest.raises(PlanLimitExceeded) as exc:
            await real(s).request_upload(PARENT_MODEL, parent, "a.pdf", 1)
        assert exc.value.details == {"key": "attachment_bytes", "limit": 0, "current": 0}

    await set_plan("business", '{"attachment_bytes": 100}')
    async with scope(factory, tenant, user) as s:
        service = real(s)
        await service.request_upload(PARENT_MODEL, parent, "a.pdf", 100)
        with pytest.raises(PlanLimitExceeded) as exc:
            await service.request_upload(PARENT_MODEL, parent, "b.pdf", 1)
        assert exc.value.details == {"key": "attachment_bytes", "limit": 100, "current": 100}

    await set_plan("enterprise", "{}")  # tanpa batas
    async with scope(factory, tenant, user) as s:
        await real(s).request_upload(PARENT_MODEL, parent, "c.pdf", 1000)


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
    async with scope(factory, tenant, user) as s:
        service = svc(s, storage, registry, quota=len(PDF))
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
        await restore_for_parent(
            s, PARENT_MODEL, parent, uuid7(), pending_ttl_seconds=3600
        )  # batch lain: tak berpengaruh
        assert await AttachmentRepository(s).get(att_id) is None
    async with scope(factory, tenant, user) as s:
        await restore_for_parent(s, PARENT_MODEL, parent, batch, pending_ttl_seconds=3600)
    async with scope(factory, tenant, user) as s:
        restored = await s.get(Attachment, att_id)
        assert restored is not None and restored.deleted_at is None and restored.version == 4


async def test_parent_restore_does_not_revive_pending_uploads(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    """#229: `pending` yang terhapus bersama induk tidak dipulihkan (pesanan kuota tanpa cek)."""
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    ready = await upload(factory, storage, registry, tenant, user, parent)
    async with scope(factory, tenant, user) as s:
        await svc(s, storage, registry).confirm_upload(ready)
    pending = await upload(factory, storage, registry, tenant, user, parent)
    async with scope(factory, tenant, user) as s:
        batch = await soft_delete_for_parent(s, PARENT_MODEL, parent)
    async with scope(factory, tenant, user) as s:
        # `pending` terhapus tetap dihitung sampai TTL: hapus induk tak membebaskan kuota.
        repo = AttachmentRepository(s)
        assert await repo.pending_of(user, pending_ttl_seconds=3600) == (1, len(PDF))
        assert await repo.usage_bytes(pending_ttl_seconds=3600) == len(PDF)
    async with scope(factory, tenant, user) as s:
        await restore_for_parent(s, PARENT_MODEL, parent, batch, pending_ttl_seconds=3600)
    async with scope(factory, tenant, user) as s:
        restored = await s.get(Attachment, ready)
        assert restored is not None and restored.deleted_at is None
        kept = await s.get(Attachment, pending)
        assert kept is not None and kept.status == "pending" and kept.deleted_at is not None
        assert await AttachmentRepository(s).usage_bytes(pending_ttl_seconds=3600) == 2 * len(PDF)
    # GC tetap mengakhiri `pending` yang terhapus: `rejected` + objek unggahan dihapus.
    with tenant_context(tenant):
        result = await gc_pending_attachments(factory, storage, settings(), clock=_later(2))
        assert result.expired == 1 and result.failures == 0
        assert not await storage.exists(f"t/{tenant}/attachments/{pending}.upload")
    assert await _status(factory, tenant, pending) == ("rejected", "expired")


async def test_quota_lock_requires_read_committed_and_bounds_the_wait(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    """#229: sama dengan kuota paket — isolasi > READ COMMITTED ditolak, tunggu kunci ≤ 3 detik."""
    tenant, user = await new_tenant(admin_engine), uuid7()
    async with factory() as s:
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        with (
            tenant_context(tenant, user_id=user),
            pytest.raises(RuntimeError, match=r"attachment quota .* READ COMMITTED"),
        ):
            await AttachmentRepository(s).lock_quota()
    async with scope(factory, tenant, user) as s:
        await AttachmentRepository(s).lock_quota()
        assert await s.scalar(text("SHOW lock_timeout")) == "3s"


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


class CountingStorage(MemoryStorage):
    """Storage palsu yang menghitung `get` penuh dan bisa dipaksa gagal saat `delete`."""

    def __init__(self) -> None:
        super().__init__(UrlSigner("test-secret-not-real"))
        self.gets = 0
        self.fail_delete = False

    async def get(self, key: str, *, max_bytes: int | None = None) -> bytes:
        self.gets += 1
        return await super().get(key, max_bytes=max_bytes)

    async def delete(self, key: str) -> None:
        if self.fail_delete:
            raise OSError("boom")
        await super().delete(key)


async def test_confirm_rejects_oversize_and_mismatch_without_full_get(
    factory: Factory, admin_engine: AsyncEngine, registry: Any
) -> None:
    storage = CountingStorage()
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    big = await upload(factory, storage, registry, tenant, user, parent, PDF)
    async with scope(factory, tenant, user) as s:
        with pytest.raises(FileTooLarge):
            await svc(s, storage, registry, attachment_max_bytes=50).confirm_upload(big)
    liar = await upload(factory, storage, registry, tenant, user, parent, declared=10)
    async with scope(factory, tenant, user) as s:
        with pytest.raises(AttachmentRejected):
            await svc(s, storage, registry).confirm_upload(liar)
    assert storage.gets == 0
    ok = await upload(factory, storage, registry, tenant, user, parent)
    async with scope(factory, tenant, user) as s:
        await svc(s, storage, registry).confirm_upload(ok)
    assert storage.gets == 1


async def _status(factory: Factory, tenant: UUID, att_id: UUID) -> tuple[str, str | None]:
    async with scope(factory, tenant, uuid7()) as s:
        row = (await s.scalars(select(Attachment).where(Attachment.id == att_id))).one()
        return row.status, row.reject_reason


def _later(hours: float) -> Callable[[], datetime]:
    return lambda: datetime.now(UTC) + timedelta(hours=hours)


async def test_gc_expires_pending_deletes_object_and_respects_rls(
    factory: Factory, admin_engine: AsyncEngine, registry: Any
) -> None:
    storage = CountingStorage()
    a, b, user = await new_tenant(admin_engine), await new_tenant(admin_engine), uuid7()
    pa, pb = await make_company(factory, a, user), await make_company(factory, b, user)
    old_a = await upload(factory, storage, registry, a, user, pa)
    old_b = await upload(factory, storage, registry, b, user, pb)
    ready_a = await upload(factory, storage, registry, a, user, pa)
    async with scope(factory, a, user) as s:
        await svc(s, storage, registry).confirm_upload(ready_a)
    conf = settings()
    with tenant_context(a):
        result = await gc_pending_attachments(factory, storage, conf, clock=_later(2))
        assert result.expired == 1 and result.failures == 0
        assert not await storage.exists(f"t/{a}/attachments/{old_a}.upload")
        assert await storage.exists(f"t/{a}/attachments/{ready_a}")  # ready tak disentuh
    assert await _status(factory, a, old_a) == ("rejected", "expired")
    assert (await _status(factory, a, ready_a))[0] == "ready"
    # tenant lain utuh: baris tetap pending dan objek tetap ada
    assert (await _status(factory, b, old_b))[0] == "pending"
    with tenant_context(b):
        assert await storage.exists(f"t/{b}/attachments/{old_b}.upload")
    # belum lewat TTL -> tidak disentuh
    fresh = await upload(factory, storage, registry, a, user, pa)
    with tenant_context(a):
        assert (await gc_pending_attachments(factory, storage, conf)).expired == 0
    assert (await _status(factory, a, fresh))[0] == "pending"


async def test_gc_is_idempotent_and_survives_delete_failures(
    factory: Factory, admin_engine: AsyncEngine, registry: Any
) -> None:
    storage = CountingStorage()
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    ids = [await upload(factory, storage, registry, tenant, user, parent) for _ in range(3)]
    conf = settings()
    storage.fail_delete = True
    with tenant_context(tenant):
        first = await gc_pending_attachments(factory, storage, conf, clock=_later(2), batch_size=2)
        assert first.expired == 3 and first.failures >= 3  # batch tak gagal; kegagalan dicatat
        assert await storage.exists(f"t/{tenant}/attachments/{ids[0]}.upload")
        storage.fail_delete = False  # run berikutnya mencoba lagi
        second = await gc_pending_attachments(factory, storage, conf, clock=_later(2))
        assert second.expired == 0 and second.failures == 0 and second.cleaned == 3
        for att_id in ids:
            assert not await storage.exists(f"t/{tenant}/attachments/{att_id}.upload")
        # Selama URL unggahnya mungkin hidup, objeknya bisa muncul lagi: diperiksa terus.
        late = f"t/{tenant}/attachments/{ids[0]}.upload"
        await storage.put(late, b"x", "application/octet-stream")
        third = await gc_pending_attachments(factory, storage, conf, clock=_later(2))
        assert third == GcResult(0, 3, 0) and not await storage.exists(late)
        # Yang masih gagal dicoba terus, setua apa pun; yang bersih tidak dipindai lagi.
        storage.fail_delete = True
        month = _later(24 * 30)
        failed = await gc_pending_attachments(factory, storage, conf, clock=month)
        assert (failed.cleaned, failed.failures) == (0, 3)
        storage.fail_delete = False
        # Satu baris per run: tiap run maju ke baris berikutnya, tidak berputar di baris yang sama.
        for _ in ids:
            step = await gc_pending_attachments(
                factory, storage, conf, clock=month, batch_size=1, max_batches=1
            )
            assert step == GcResult(0, 1, 0)
        old = await gc_pending_attachments(factory, storage, conf, clock=month)
        assert old == GcResult(0, 0, 0)
    assert await _status(factory, tenant, ids[0]) == ("rejected", "expired")


async def test_confirm_after_gc_is_rejected(
    factory: Factory, admin_engine: AsyncEngine, registry: Any
) -> None:
    storage = CountingStorage()
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    att_id = await upload(factory, storage, registry, tenant, user, parent)
    with tenant_context(tenant):
        await gc_pending_attachments(factory, storage, settings(), clock=_later(2))
    async with scope(factory, tenant, user) as s:
        with pytest.raises(AttachmentRejected):
            await svc(s, storage, registry).confirm_upload(att_id)


class RecordingQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[UUID, str, str | None]] = []

    async def enqueue(
        self,
        name: str,
        payload: dict[str, Any],
        *,
        run_at: datetime | None = None,
        max_attempts: int = 5,
        idempotency_key: str | None = None,
    ) -> str:
        self.calls.append((require_tenant_id(), name, idempotency_key))
        return "job"


async def test_gc_job_registered_and_enqueue_per_active_tenant(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    assert job_handlers.get(GC_JOB) is not None
    t1, t2 = await new_tenant(admin_engine), await new_tenant(admin_engine)
    queue = RecordingQueue()
    count = await enqueue_gc_for_active_tenants(queue, factory, bucket="b1")
    assert count == len(queue.calls) >= 2
    assert {(t1, GC_JOB, f"{GC_JOB}:b1"), (t2, GC_JOB, f"{GC_JOB}:b1")} <= set(queue.calls)


async def test_rejected_confirm_keeps_reserving_while_upload_url_lives(
    factory: Factory, admin_engine: AsyncEngine, storage: MemoryStorage, registry: Any
) -> None:
    """#247: penolakan `confirm` tak membatalkan URL PUT, jadi kuotanya belum bebas."""
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    size = len(HTML)
    limits: dict[str, Any] = {"quota": size, "attachment_upload_url_ttl_seconds": 300}
    rejected = await upload(factory, storage, registry, tenant, user, parent, HTML)
    async with scope(factory, tenant, user) as s:
        with pytest.raises(TypeNotAllowed):
            await svc(s, storage, registry).confirm_upload(rejected)

    async def age(seconds: int) -> None:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE attachments SET created_at = now() - make_interval(secs => :s) "
                    "WHERE id = :i"
                ),
                {"s": seconds, "i": rejected},
            )

    async def request(**kw: Any) -> None:
        async with scope(factory, tenant, user) as s:
            await svc(s, storage, registry, **kw).request_upload(
                PARENT_MODEL, parent, "a.pdf", size
            )

    await age(290)
    with pytest.raises(PlanLimitExceeded) as exc:
        await request(**limits)
    assert exc.value.details["current"] == size
    with pytest.raises(PendingLimitExceeded):  # juga di batas per pengguna
        await request(attachment_max_bytes=size, attachment_pending_max_files_per_user=1)
    await age(310)
    await request(**limits)


async def test_gc_sweeps_upload_object_left_on_ready_rows(
    factory: Factory, admin_engine: AsyncEngine, registry: Any, tmp_path: Path
) -> None:
    """#247: PUT ulang setelah `ready` meninggalkan `<id>.upload` (adapter filesystem lokal)."""
    storage = LocalFileStorage(tmp_path, UrlSigner("test-secret-not-real"))
    tenant, user = await new_tenant(admin_engine), uuid7()
    parent = await make_company(factory, tenant, user)
    ids = [await upload(factory, storage, registry, tenant, user, parent) for _ in range(3)]
    for att_id in ids:
        async with scope(factory, tenant, user) as s:
            await svc(s, storage, registry).confirm_upload(att_id)
    with tenant_context(tenant):
        late = [tenant_key("attachments", f"{i}.upload") for i in ids]
        final = [tenant_key("attachments", str(i)) for i in ids]
        for key in late:
            await storage.put(key, PDF, "application/octet-stream")
        # Selama URL unggah mungkin hidup belum disentuh: objeknya bisa muncul lagi.
        young = await gc_pending_attachments(factory, storage, settings())
        assert young.uploads_swept == 0 and await storage.exists(late[0])
        # Kapasitas satu run lebih kecil dari jumlah baris: run berikutnya maju.
        for expected in (1, 1, 1, 0):
            result = await gc_pending_attachments(
                factory, storage, settings(), clock=_later(25), batch_size=1, max_batches=1
            )
            assert result.uploads_swept == expected and result.failures == 0
        for key, kept in zip(late, final, strict=True):
            assert not await storage.exists(key)
            assert await storage.get(kept) == PDF
    assert (await _status(factory, tenant, ids[0]))[0] == "ready"
