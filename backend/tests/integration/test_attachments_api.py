# ruff: noqa: F811
"""API HTTP `/api/v1/attachments/*` (CORE-ATT-01..04) dengan RBAC dua lapis (ADR 0009 addendum).

Lapis 1 = permission lampiran (`core.attachments.*`); lapis 2 = permission induk
(`org.company.view/edit`) + `DataScope`. Isolasi tenant per rute juga diuji harness isolasi.
"""

from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.adapters.mailer import MemoryMailer
from app.core.adapters.storage import MemoryStorage, UrlSigner
from app.core.config import get_settings
from app.core.db import get_session
from app.core.ids import uuid7
from app.core.ports.providers import get_access_token_codec, get_mailer, get_storage
from app.core.security.tokens import AccessTokenCodec
from app.core.tenancy.context import tenant_context
from app.framework.attachments.gc import gc_pending_attachments
from app.framework.attachments.repository import AttachmentRepository
from app.framework.attachments.service import final_key, upload_key
from app.main import create_app
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import World, add_member, build_world, tenant_headers
from tests.integration.test_attachments import PDF, Factory, att_tables  # noqa: F401
from tests.integration.test_auth import _client, auth_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/attachments"
ATT = ["core.attachments.view", "core.attachments.create"]
ORG = ["org.company.view", "org.company.edit"]


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None, att_tables: None) -> Factory:
    return session_factory


@pytest.fixture
def storage() -> MemoryStorage:
    return MemoryStorage(UrlSigner("test-secret-not-real-0123456789abcdef"))


@pytest.fixture
async def app(factory: Factory, storage: MemoryStorage) -> Any:
    application = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    application.dependency_overrides[get_session] = _session
    application.dependency_overrides[get_storage] = lambda: storage
    application.dependency_overrides[get_mailer] = lambda: MemoryMailer()
    application.dependency_overrides[get_access_token_codec] = lambda: AccessTokenCodec(
        "t" * 48, 900
    )
    return application


@pytest.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(app, f"10.8.{uuid7().int % 250}.{uuid7().int % 250 + 1}") as c:
        yield c


@pytest.fixture
async def world(admin_engine: AsyncEngine, factory: Factory) -> World:
    return await build_world(admin_engine)


async def _hdr(
    app: Any,
    client: httpx.AsyncClient,
    admin: AsyncEngine,
    tenant_id: UUID,
    perms: list[str],
    scopes: list[ScopeSpec] | None = None,
) -> dict[str, str]:
    user_id, email, *_ = await add_member(
        admin, tenant_id, permissions=perms, scope_all=scopes is None, scopes=scopes
    )
    return await tenant_headers(app, client, user_id, email, tenant_id)


def _body(parent: UUID, size: int = len(PDF)) -> dict[str, object]:
    return {"parent_model": "org.company", "parent_id": str(parent), "filename": "a.pdf",
            "size_bytes": size}  # fmt: skip


async def _upload(
    client: httpx.AsyncClient, storage: MemoryStorage, tenant_id: UUID, parent: UUID, h: Any
) -> str:
    """Minta upload → PUT ke storage dev (simulasi klien) → id lampiran (belum confirm)."""
    r = await client.post(f"{API}/uploads", json=_body(parent), headers=h)
    assert r.status_code == 201, r.text
    att_id = str(r.json()["attachment"]["id"])
    with tenant_context(tenant_id):
        await storage.put(upload_key(UUID(att_id)), PDF, "application/octet-stream")
    return att_id


async def _ready(
    client: httpx.AsyncClient, storage: MemoryStorage, tenant_id: UUID, parent: UUID, h: Any
) -> str:
    att_id = await _upload(client, storage, tenant_id, parent, h)
    r = await client.post(f"{API}/{att_id}/confirm", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "ready", r.text
    return att_id


def _same(a: httpx.Response, b: httpx.Response) -> bool:
    return (a.status_code, a.json()) == (b.status_code, b.json())


async def test_requires_token(client: httpx.AsyncClient, world: World) -> None:
    assert (await client.post(f"{API}/uploads", json=_body(world.company_x))).status_code == 401
    assert (await client.get(API, params=_body(world.company_x))).status_code == 401


async def test_attachment_permission_is_layer_one(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    view_only = await _hdr(
        app, client, admin_engine, world.tenant_id, ["core.attachments.view", *ORG]
    )
    r = await client.post(f"{API}/uploads", json=_body(world.company_x), headers=view_only)
    assert r.status_code == 403 and r.json()["code"] == "permission.denied"
    create_only = await _hdr(
        app, client, admin_engine, world.tenant_id, ["core.attachments.create", *ORG]
    )
    params = {"parent_model": "org.company", "parent_id": str(world.company_x)}
    assert (await client.get(API, params=params, headers=create_only)).status_code == 403


async def test_without_parent_permission_is_403_without_oracle(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    storage: MemoryStorage,
) -> None:
    full = await _hdr(app, client, admin_engine, world.tenant_id, [*ATT, *ORG])
    att_id = await _ready(client, storage, world.tenant_id, world.company_x, full)
    h = await _hdr(app, client, admin_engine, world.tenant_id, ATT)  # tanpa org.company.*
    for parent in (world.company_x, uuid7()):  # ada maupun tidak ada → respons identik
        up = await client.post(f"{API}/uploads", json=_body(parent), headers=h)
        assert up.status_code == 403 and up.json()["code"] == "permission.denied"
        ls = await client.get(
            API, params={"parent_model": "org.company", "parent_id": str(parent)}, headers=h
        )
        assert _same(up, ls)
    pending = await _upload(client, storage, world.tenant_id, world.company_x, full)
    # Jalur attachment_id: id ada (ready/pending) tanpa izin induk == id acak → 404 identik.
    for path in ("download-url", "confirm"):
        call = client.get if path == "download-url" else client.post
        ghost = await call(f"{API}/{uuid7()}/{path}", headers=h)
        assert ghost.status_code == 404
        for existing in (att_id, pending):
            assert _same(await call(f"{API}/{existing}/{path}", headers=h), ghost)
    # Hanya izin baca induk: unduh/daftar boleh, upload (write) tidak.
    ro = await _hdr(app, client, admin_engine, world.tenant_id, [*ATT, "org.company.view"])
    assert (await client.get(f"{API}/{att_id}/download-url", headers=ro)).status_code == 200
    assert (
        await client.post(f"{API}/uploads", json=_body(world.company_x), headers=ro)
    ).status_code == 403


async def test_full_flow_in_active_tenant(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    storage: MemoryStorage,
) -> None:
    h = await _hdr(app, client, admin_engine, world.tenant_id, [*ATT, *ORG])
    att_id = await _upload(client, storage, world.tenant_id, world.company_x, h)
    r = await client.post(f"{API}/{att_id}/confirm", headers=h)
    assert r.status_code == 200 and r.json()["content_type"] == "application/pdf"
    params = {"parent_model": "org.company", "parent_id": str(world.company_x)}
    r = await client.get(API, params=params, headers=h)
    assert r.status_code == 200 and [a["id"] for a in r.json()] == [att_id]
    r = await client.get(f"{API}/{att_id}/download-url", headers=h)
    assert r.status_code == 200 and r.json()["filename"] == "a.pdf"
    ghost = await client.get(f"{API}/{uuid7()}/download-url", headers=h)
    assert ghost.status_code == 404


async def test_delete_one_file(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    storage: MemoryStorage, factory: Factory, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    tenant, parent = world.tenant_id, world.company_x
    remove = "core.attachments.delete"
    full = await _hdr(app, client, admin_engine, tenant, [*ATT, remove, *ORG])
    gone = await _ready(client, storage, tenant, parent, full)
    kept = await _ready(client, storage, tenant, parent, full)
    pending = await _upload(client, storage, tenant, parent, full)
    query = {"parent_model": "org.company", "parent_id": str(parent)}
    listed = (await client.get(API, params=query, headers=full)).json()
    assert [(a["id"], a["added_after_approval"]) for a in listed] == [(gone, False), (kept, False)]
    async with admin_engine.connect() as conn:
        name = text("SELECT full_name FROM users WHERE id = :i")
        expected = await conn.scalar(name, {"i": listed[0]["uploaded_by"]})
    assert expected and {a["uploaded_by_name"] for a in listed} == {expected}

    async def delete(att: Any, who: dict[str, str]) -> httpx.Response:
        return await client.delete(f"{API}/{att}", headers=who)

    # Izin mengunggah tidak cukup; tanpa izin ubah induk sama dengan berkas yang tak ada.
    uploader = await _hdr(app, client, admin_engine, tenant, [*ATT, *ORG])
    assert (await delete(gone, uploader)).status_code == 403
    ghost = await delete(uuid7(), full)
    assert ghost.status_code == 404
    reader = await _hdr(app, client, admin_engine, tenant, [*ATT, remove, "org.company.view"])
    y_only = [ScopeSpec(world.company_y)]
    outsider = await _hdr(app, client, admin_engine, tenant, [*ATT, remove, *ORG], y_only)
    for who in (reader, outsider):
        assert _same(await delete(gone, who), ghost)
    assert _same(await delete(pending, full), ghost)  # hanya berkas yang tampil di daftar

    assert (await delete(gone, full)).status_code == 204
    with tenant_context(tenant):
        assert not await storage.exists(final_key(UUID(gone)))  # tidak menunggu GC
    assert _same(await delete(gone, full), ghost)
    assert (await client.get(f"{API}/{gone}/download-url", headers=full)).status_code == 404

    # Objek yang gagal dihapus tidak menggagalkan permintaan; GC mengulanginya.
    other = await _ready(client, storage, tenant, parent, full)
    with monkeypatch.context() as broken:
        broken.setattr(storage, "delete", AsyncMock(side_effect=OSError("down")))
        assert (await delete(other, full)).status_code == 204
    with tenant_context(tenant):
        assert await storage.exists(final_key(UUID(other)))

    # Tidak ikut kembali bersama induknya, dan kuotanya bebas.
    with tenant_context(tenant):
        async with factory() as s:
            files = AttachmentRepository(s)
            batch = await files.soft_delete_for_parent("org.company", parent)
            await files.restore_for_parent("org.company", parent, batch)
            assert await files.usage_bytes(pending_ttl_seconds=0) == len(PDF)
            await s.commit()
        await gc_pending_attachments(factory, storage, get_settings())
        assert not await storage.exists(final_key(UUID(other)))
        assert await storage.exists(final_key(UUID(kept)))
    left = (await client.get(API, params=query, headers=full)).json()
    assert [a["id"] for a in left] == [kept]
    async with admin_engine.connect() as conn:
        audit = "SELECT action FROM audit_log WHERE entity_id = :i ORDER BY id DESC LIMIT 1"
        assert await conn.scalar(text(audit), {"i": UUID(gone)}) == "delete"


async def test_limited_scope_hides_company_outside_scope(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    storage: MemoryStorage,
) -> None:
    full = await _hdr(app, client, admin_engine, world.tenant_id, [*ATT, *ORG])
    att_x = await _ready(client, storage, world.tenant_id, world.company_x, full)
    h = await _hdr(
        app, client, admin_engine, world.tenant_id, [*ATT, *ORG], [ScopeSpec(world.company_y)]
    )
    missing = await client.post(f"{API}/uploads", json=_body(uuid7()), headers=h)
    outside = await client.post(f"{API}/uploads", json=_body(world.company_x), headers=h)
    assert outside.status_code == 404 and _same(outside, missing)
    params = {"parent_model": "org.company", "parent_id": str(world.company_x)}
    assert (await client.get(API, params=params, headers=h)).status_code == 404
    assert (await client.get(f"{API}/{att_x}/download-url", headers=h)).status_code == 404
    assert (await client.post(f"{API}/{att_x}/confirm", headers=h)).status_code == 404
    inside = await client.post(f"{API}/uploads", json=_body(world.company_y), headers=h)
    assert inside.status_code == 201


async def test_other_tenant_sees_nothing(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    storage: MemoryStorage,
) -> None:
    other = await build_world(admin_engine)
    full = await _hdr(app, client, admin_engine, world.tenant_id, [*ATT, *ORG])
    att_id = await _ready(client, storage, world.tenant_id, world.company_x, full)
    h = await _hdr(app, client, admin_engine, other.tenant_id, [*ATT, *ORG])
    params = {"parent_model": "org.company", "parent_id": str(world.company_x)}
    assert (await client.get(API, params=params, headers=h)).status_code == 404
    up = await client.post(f"{API}/uploads", json=_body(world.company_x), headers=h)
    assert up.status_code == 404
    assert (await client.get(f"{API}/{att_id}/download-url", headers=h)).status_code == 404
    assert (await client.post(f"{API}/{att_id}/confirm", headers=h)).status_code == 404


async def test_unregistered_parent_model_is_403_after_layer_one(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world.tenant_id, [*ATT, *ORG])
    body = {**_body(world.company_x), "parent_model": "x.y"}
    r = await client.post(f"{API}/uploads", json=body, headers=h)
    assert r.status_code == 403 and r.json()["code"] == "attachment.parent_forbidden"
    params = {"parent_model": "x.y", "parent_id": str(world.company_x)}
    r = await client.get(API, params=params, headers=h)
    assert r.status_code == 403 and r.json()["code"] == "attachment.parent_forbidden"


async def test_active_company_header_does_not_restrict_attachments(
    app: Any,
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    world: World,
    storage: MemoryStorage,
) -> None:
    """Lampiran tidak difilter `X-Company-Id` (`__active_company_filter__=False`); batasnya
    hanya `DataScope` + izin induk."""
    h = await _hdr(app, client, admin_engine, world.tenant_id, [*ATT, *ORG])
    att_y = await _ready(client, storage, world.tenant_id, world.company_y, h)
    hx = {**h, "X-Company-Id": str(world.company_x)}
    params = {"parent_model": "org.company", "parent_id": str(world.company_y)}
    r = await client.get(API, params=params, headers=hx)
    assert r.status_code == 200 and [a["id"] for a in r.json()] == [att_y]
    assert (await client.get(f"{API}/{att_y}/download-url", headers=hx)).status_code == 200
    up = await client.post(f"{API}/uploads", json=_body(world.company_y), headers=hx)
    assert up.status_code == 201
