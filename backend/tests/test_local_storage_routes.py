"""Rute dev `/_local-storage` (#161): tanda tangan, batas ukuran, header, dan gerbang pemasangan."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

import httpx
import pytest

from app.core.adapters.storage import LocalFileStorage, MemoryStorage, UrlSigner
from app.core.config import get_settings
from app.core.ports.providers import get_storage_provider
from app.core.ports.storage import PresignedUrl, tenant_key
from app.core.tenancy.context import tenant_context
from app.main import create_app
from tests.test_route_access_meta import api_routes

SECRET = "local-route-test-secret-not-real-0123456789"
TENANT, OTHER = uuid4(), uuid4()


class _Clock:
    now = datetime(2030, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture(params=["memory", "local"])
def store(
    request: pytest.FixtureRequest, clock: _Clock, tmp_path: Path
) -> MemoryStorage | LocalFileStorage:
    signer = UrlSigner(SECRET, clock)
    if request.param == "local":
        return LocalFileStorage(tmp_path, signer)
    return MemoryStorage(signer)


@pytest.fixture
async def client(store: MemoryStorage | LocalFileStorage) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()
    app.dependency_overrides[get_storage_provider] = lambda: lambda: store
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _upload(store: Any, name: str = "a.bin", max_bytes: int = 8) -> tuple[str, PresignedUrl]:
    with tenant_context(TENANT):
        key = tenant_key("files", name)
        return key, await store.presigned_upload_url(key, "image/png", max_bytes, 60)


async def _download(store: Any, key: str, **kwargs: Any) -> str:
    with tenant_context(TENANT):
        return str((await store.presigned_download_url(key, 60, **kwargs)).url)


def _edit(url: str, **changes: str | None) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query)) | changes
    return f"{parts.path}?{urlencode({k: v for k, v in query.items() if v is not None})}"


def _assert_forbidden(r: httpx.Response) -> None:
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "storage.url_invalid"


async def test_round_trip_and_response_headers(client: httpx.AsyncClient, store: Any) -> None:
    key, up = await _upload(store)
    r = await client.put(up.url, content=b"12345678", headers=up.headers)
    assert r.status_code == 204, r.text

    plain = await client.get(await _download(store, key))
    assert (plain.status_code, plain.content) == (200, b"12345678")
    assert plain.headers["content-type"] == "application/octet-stream"
    assert plain.headers["x-content-type-options"] == "nosniff"
    assert plain.headers["content-security-policy"] == "sandbox"
    assert plain.headers["cache-control"] == "private, no-store"

    forced = {"Content-Type": "image/png", "Content-Disposition": 'inline; filename="x.png"'}
    r = await client.get(await _download(store, key, response_headers=forced))
    assert r.headers["content-type"] == "image/png"
    assert r.headers["content-disposition"] == forced["Content-Disposition"]
    assert r.headers["x-content-type-options"] == "nosniff"


async def test_missing_object_is_404(client: httpx.AsyncClient, store: Any) -> None:
    with tenant_context(TENANT):
        key = tenant_key("files", "none.bin")
    r = await client.get(await _download(store, key))
    assert (r.status_code, r.json()["code"]) == (404, "record.not_found")


@pytest.mark.parametrize(
    "changes",
    [
        {"sig": "0" * 64},
        {"sig": "é"},
        {"sig": None},
        {"exp": None},
        {"exp": "abc"},
        {"exp": "9999999999"},
        {"max_bytes": "9999"},
        {"max_bytes": "x"},
        {"rh": "{"},
        {"rh": "[1]"},
        {"rh": '{"content-type":1}'},
        {"rh": '{"content-type":"text/html"}'},
        {"rh": "[" * 5_000},
    ],
)
async def test_tampered_params_are_403(
    client: httpx.AsyncClient, store: Any, changes: dict[str, str | None]
) -> None:
    _, up = await _upload(store)
    url = _edit(up.url, **changes)
    _assert_forbidden(await client.put(url, content=b"x", headers=up.headers))


async def test_wrong_method_key_content_type_and_expiry_are_403(
    client: httpx.AsyncClient, store: Any, clock: _Clock
) -> None:
    key, up = await _upload(store)
    down = await _download(store, key)
    _assert_forbidden(await client.get(up.url))
    _assert_forbidden(await client.put(down, content=b"x", headers=up.headers))
    _assert_forbidden(await client.put(up.url, content=b"x", headers={"Content-Type": "text/html"}))
    _assert_forbidden(await client.put(up.url, content=b"x"))
    for tampered in (
        up.url.replace("a.bin", "b.bin"),
        up.url.replace(str(TENANT), "not-a-uuid"),
        up.url.replace("/t/", "/x/"),
        up.url.replace("/files/", "/%2e%2e/"),
    ):
        _assert_forbidden(await client.put(tampered, content=b"x", headers=up.headers))
    clock.now += timedelta(seconds=61)
    _assert_forbidden(await client.put(up.url, content=b"x", headers=up.headers))
    _assert_forbidden(await client.get(down))


async def test_signature_is_bound_to_tenant_key(client: httpx.AsyncClient, store: Any) -> None:
    key, up = await _upload(store)
    with tenant_context(OTHER):
        await store.put(key.replace(str(TENANT), str(OTHER)), b"secret", "image/png")
    for url in (up.url, await _download(store, key)):
        moved = url.replace(str(TENANT), str(OTHER))
        _assert_forbidden(await client.put(moved, content=b"x", headers=up.headers))
        _assert_forbidden(await client.get(moved))


@pytest.mark.parametrize("streamed", [False, True])
async def test_oversized_body_is_413_and_not_stored(
    client: httpx.AsyncClient, store: Any, streamed: bool
) -> None:
    key, up = await _upload(store)

    async def chunks() -> AsyncIterator[bytes]:  # tanpa Content-Length
        for _ in range(3):
            yield b"1234"

    body: Any = chunks() if streamed else b"123456789"
    r = await client.put(up.url, content=body, headers=up.headers)
    assert (r.status_code, r.json()["code"]) == (413, "storage.body_too_large")
    with tenant_context(TENANT):
        assert not await store.exists(key)


@pytest.mark.parametrize(
    ("environment", "backend", "mounted"),
    [
        ("local", "local", True),
        ("test", "memory", True),
        ("preview", "local", False),
        ("staging", "local", False),
        ("production", "memory", False),
        ("local", "s3", False),
    ],
)
def test_route_mounted_only_for_dev_storage(
    monkeypatch: pytest.MonkeyPatch, environment: str, backend: str, mounted: bool
) -> None:
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv("STORAGE_BACKEND", backend)
    get_settings.cache_clear()
    try:
        app = create_app()
        paths = [rc.path or "" for rc in api_routes(app)]
        assert any(p.startswith("/_local-storage") for p in paths) is mounted
    finally:
        get_settings.cache_clear()
