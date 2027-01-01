"""API unggah/unduh logo company (CORE-ORG-01) + verifikasi objek saat PATCH (#69)."""

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.adapters.storage import LocalFileStorage, MemoryStorage, UrlSigner
from app.core.config import Settings, get_settings
from app.core.ids import uuid7
from app.core.ports.providers import get_storage_provider
from app.core.tenancy.context import tenant_context
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import World, build_world
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import app, client, factory, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_org_api import API, _code, _hdr
from tests.integration.test_plan_quota import set_plan

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64
JPEG = b"\xff\xd8\xff" + b"x" * 64
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"x" * 64
MIB = 1024 * 1024
PERMS = ["org.company.view", "org.company.edit"]


@pytest.fixture
def storage(app: Any) -> MemoryStorage:  # noqa: F811
    store = MemoryStorage(UrlSigner("logo-test-secret-not-real-0123456789"))
    app.dependency_overrides[get_storage_provider] = lambda: lambda: store
    return store


def _url(company: object, tail: str = "") -> str:
    return f"{API}/companies/{company}{tail}"


async def _put(storage: MemoryStorage, world: World, key: str, data: bytes, kind: str) -> None:  # noqa: F811
    with tenant_context(world.tenant_id):
        await storage.put(key, data, kind)


@pytest.mark.parametrize(
    ("content_type", "ext", "data"),
    [("image/png", "png", PNG), ("image/jpeg", "jpg", JPEG), ("image/webp", "webp", WEBP)],
)
async def test_upload_set_view_and_remove_logo(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    admin_engine: AsyncEngine,
    world: World,  # noqa: F811
    storage: MemoryStorage,
    content_type: str,
    ext: str,
    data: bytes,
) -> None:
    h = await _hdr(app, client, admin_engine, world, PERMS)
    cid = world.company_x
    none = await client.get(_url(cid, "/logo/download-url"), headers=h)
    assert (none.status_code, _code(none)) == (404, "record.not_found")

    ticket = await client.post(
        _url(cid, "/logo/upload-url"),
        json={"content_type": content_type, "size": len(data)},
        headers=h,
    )
    assert ticket.status_code == 200, ticket.text
    body = ticket.json()
    key = body["logo_key"]
    assert key.startswith(f"t/{world.tenant_id}/logos/{cid}/") and key.endswith(f".{ext}")
    upload = body["upload"]
    assert upload["method"] == "PUT" and upload["headers"] == {"Content-Type": content_type}
    assert f"max_bytes={len(data)}" in upload["url"]

    await _put(storage, world, key, data, content_type)
    patched = await client.patch(_url(cid), json={"logo_key": key}, headers={**h, "If-Match": "1"})
    assert patched.status_code == 200, patched.text
    link = await client.get(_url(cid, "/logo/download-url"), headers=h)
    assert link.status_code == 200 and "nosniff" in link.json()["url"]
    query = parse_qs(urlsplit(link.json()["url"]).query)
    forced = json.loads(query["rh"][0])
    assert forced["content-disposition"] == f'inline; filename="logo.{ext}"'

    removed = await client.patch(_url(cid), json={"logo_key": None}, headers={**h, "If-Match": "2"})
    assert removed.status_code == 200 and removed.json()["logo_key"] is None
    assert (await client.get(_url(cid, "/logo/download-url"), headers=h)).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"content_type": "image/svg+xml", "size": 10},
        {"content_type": "application/pdf", "size": 10},
        {"content_type": "image/png", "size": MIB + 1},
        {"content_type": "image/png", "size": 0},
        {"content_type": "image/png", "size": 10, "logo_key": "t/x/logos/y/z.png"},
    ],
)
async def test_upload_url_rejects_bad_type_size_and_client_key(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    admin_engine: AsyncEngine,
    world: World,  # noqa: F811
    storage: MemoryStorage,
    body: dict[str, object],
) -> None:
    h = await _hdr(app, client, admin_engine, world, PERMS)
    r = await client.post(_url(world.company_x, "/logo/upload-url"), json=body, headers=h)
    assert (r.status_code, _code(r)) == (422, "request.invalid")


async def test_permission_tenant_and_scope(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    admin_engine: AsyncEngine,
    world: World,  # noqa: F811
    storage: MemoryStorage,
) -> None:
    body = {"content_type": "image/png", "size": MIB}
    url = _url(world.company_x, "/logo/upload-url")
    viewer = await _hdr(app, client, admin_engine, world, ["org.company.view"])
    assert (await client.post(url, json=body, headers=viewer)).status_code == 403
    nobody = await _hdr(app, client, admin_engine, world, [])
    download = _url(world.company_x, "/logo/download-url")
    assert (await client.get(download, headers=nobody)).status_code == 403

    other = await build_world(admin_engine)
    stranger = await _hdr(app, client, admin_engine, other, PERMS)
    for company in (world.company_x, uuid7()):  # milik tenant lain ≡ tak ada
        r = await client.post(_url(company, "/logo/upload-url"), json=body, headers=stranger)
        assert (r.status_code, _code(r)) == (404, "record.not_found")
        got = await client.get(_url(company, "/logo/download-url"), headers=stranger)
        assert (got.status_code, _code(got)) == (404, "record.not_found")

    limited = await _hdr(
        app, client, admin_engine, world, PERMS, scopes=[ScopeSpec(company_id=world.company_y)]
    )
    assert (await client.post(url, json=body, headers=limited)).status_code == 404


@pytest.mark.parametrize(
    ("data", "stored_type", "code"),
    [
        (None, "image/png", "org.logo_missing"),
        (PNG[:8] + b"x" * MIB, "image/png", "org.logo_too_large"),
        (PNG, "image/svg+xml", "org.logo_type_not_allowed"),
        (b"<svg xmlns='x'/>", "image/png", "org.logo_type_not_allowed"),
        (JPEG, "image/png", "org.logo_type_not_allowed"),
    ],
)
async def test_patch_verifies_stored_object(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    admin_engine: AsyncEngine,
    world: World,  # noqa: F811
    storage: MemoryStorage,
    data: bytes | None,
    stored_type: str,
    code: str,
) -> None:
    h = await _hdr(app, client, admin_engine, world, PERMS)
    cid = world.company_x
    key = f"t/{world.tenant_id}/logos/{cid}/{uuid7()}.png"
    if data is not None:
        await _put(storage, world, key, data, stored_type)
    r = await client.patch(_url(cid), json={"logo_key": key}, headers={**h, "If-Match": "1"})
    assert (r.status_code, _code(r)) == (422, code), r.text
    assert (await client.get(_url(cid), headers=h)).json()["logo_key"] is None


async def test_download_url_hidden_for_company_outside_scope(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    admin_engine: AsyncEngine,
    world: World,  # noqa: F811
    storage: MemoryStorage,
) -> None:
    full = await _hdr(app, client, admin_engine, world, PERMS)
    cid = world.company_x
    key = f"t/{world.tenant_id}/logos/{cid}/{uuid7()}.png"
    await _put(storage, world, key, PNG, "image/png")
    r = await client.patch(_url(cid), json={"logo_key": key}, headers={**full, "If-Match": "1"})
    assert r.status_code == 200, r.text
    assert (await client.get(_url(cid, "/logo/download-url"), headers=full)).status_code == 200

    limited = await _hdr(
        app, client, admin_engine, world, PERMS, scopes=[ScopeSpec(company_id=world.company_y)]
    )
    hidden = await client.get(_url(cid, "/logo/download-url"), headers=limited)
    assert (hidden.status_code, _code(hidden)) == (404, "record.not_found")


async def test_patch_verifies_object_on_local_file_storage(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    admin_engine: AsyncEngine,
    world: World,  # noqa: F811
    tmp_path: Path,
) -> None:
    store = LocalFileStorage(tmp_path, UrlSigner("logo-test-secret-not-real-0123456789"))
    app.dependency_overrides[get_storage_provider] = lambda: lambda: store
    h = await _hdr(app, client, admin_engine, world, PERMS)
    cid = world.company_x
    key = f"t/{world.tenant_id}/logos/{cid}/{uuid7()}.png"
    with tenant_context(world.tenant_id):
        await store.put(key, PNG, "image/png")
        assert await store.get(key, max_bytes=8) == PNG[:8]
    r = await client.patch(_url(cid), json={"logo_key": key}, headers={**h, "If-Match": "1"})
    assert r.status_code == 200 and r.json()["logo_key"] == key, r.text


async def test_upload_patch_download_through_local_storage_route(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    admin_engine: AsyncEngine,
    world: World,  # noqa: F811
    tmp_path: Path,
) -> None:
    store = LocalFileStorage(tmp_path, UrlSigner("logo-test-secret-not-real-0123456789"))
    app.dependency_overrides[get_storage_provider] = lambda: lambda: store
    h = await _hdr(app, client, admin_engine, world, PERMS)
    cid = world.company_x
    ticket = await client.post(
        _url(cid, "/logo/upload-url"),
        json={"content_type": "image/png", "size": len(PNG)},
        headers=h,
    )
    assert ticket.status_code == 200, ticket.text
    upload, key = ticket.json()["upload"], ticket.json()["logo_key"]
    # Tanpa header auth: hanya tanda tangan.
    put = await client.put(upload["url"], content=PNG, headers=upload["headers"])
    assert put.status_code == 204, put.text
    patched = await client.patch(_url(cid), json={"logo_key": key}, headers={**h, "If-Match": "1"})
    assert patched.status_code == 200, patched.text
    link = await client.get(_url(cid, "/logo/download-url"), headers=h)
    got = await client.get(link.json()["url"])
    assert (got.status_code, got.content) == (200, PNG)
    assert got.headers["content-type"] == "image/png"


@pytest.mark.parametrize(
    "template",
    [
        "t/{tenant}/legacy/logo.png",  # di luar prefiks logo
        "t/{tenant}/logos/{other}/logo.png",  # prefiks company lain
        "t/{tenant}/logos/{company}/logo.svg",  # bukan gambar yang diizinkan
    ],
)
async def test_download_url_hidden_for_legacy_logo_key(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    admin_engine: AsyncEngine,
    world: World,  # noqa: F811
    storage: MemoryStorage,
    template: str,
) -> None:
    h = await _hdr(app, client, admin_engine, world, PERMS)
    cid = world.company_x
    key = template.format(tenant=world.tenant_id, company=cid, other=world.company_y)
    async with admin_engine.begin() as conn:  # data lama: melewati validasi service
        await conn.execute(
            text("UPDATE companies SET logo_key = :k WHERE id = :i"), {"k": key, "i": cid}
        )
    r = await client.get(_url(cid, "/logo/download-url"), headers=h)
    assert (r.status_code, _code(r)) == (404, "record.not_found")


async def test_logo_upload_url_is_rate_limited_and_counts_against_quota(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    admin_engine: AsyncEngine,
    world: World,  # noqa: F811
    storage: MemoryStorage,
) -> None:
    """#247: tiket logo dibatasi seperti tiket lampiran dan memesan kuota penyimpanan."""
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, attachment_uploads_per_minute_per_user=2
    )
    h = await _hdr(app, client, admin_engine, world, PERMS)
    url = _url(world.company_x, "/logo/upload-url")
    body = {"content_type": "image/png", "size": len(PNG)}
    for _ in range(2):
        assert (await client.post(url, json=body, headers=h)).status_code == 200
    limited = await client.post(url, json=body, headers=h)
    assert (limited.status_code, _code(limited)) == (429, "attachment.rate_limited")
    assert limited.headers["retry-after"] == "60"
    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT status, size_bytes, storage_key FROM attachments "
                    "WHERE tenant_id = :t AND parent_id = :p"
                ),
                {"t": world.tenant_id, "p": world.company_x},
            )
        ).all()
    assert [(r.status, r.size_bytes) for r in rows] == [("pending", len(PNG))] * 2
    assert all("/upload-tickets/" in r.storage_key for r in rows)

    # Kuota: dua tiket di atas memesan byte; tiket berikutnya melewati batas paket.
    app.dependency_overrides.pop(get_settings)
    await set_plan(admin_engine, world.tenant_id, "business", attachment_bytes=2 * len(PNG))
    full = await client.post(url, json=body, headers=h)
    assert (full.status_code, _code(full)) == (409, "plan.limit_exceeded")
