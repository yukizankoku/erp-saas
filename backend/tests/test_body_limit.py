"""Batas ukuran body HTTP (#370): ditolak sebelum isinya dibaca, dengan galat berkode."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import Request

from app.framework.body_limit import MAX_BODY_BYTES, SELF_LIMITED
from app.framework.list_import import _read_body
from app.main import create_app
from tests.test_route_access_meta import api_routes

LOGIN = "/api/v1/auth/login"
JSON = {"Content-Type": "application/json"}
CHUNK = b" " * (64 * 1024)


class Upload:
    """Body bertahap (tanpa Content-Length) yang mencatat berapa byte benar-benar diambil."""

    def __init__(self, size: int) -> None:
        self.size, self.sent = size, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while self.sent < self.size:
            self.sent += len(CHUNK)
            yield CHUNK


@pytest.fixture
def app() -> Any:
    return create_app()


async def _post(app: Any, path: str, content: Any, method: str = "POST", **headers: str) -> Any:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, content=content, headers=JSON | headers)


async def test_declared_size_over_the_limit_is_refused_with_a_coded_problem(app: Any) -> None:
    r = await _post(app, LOGIN, b" " * (MAX_BODY_BYTES + 1), **{"Accept-Language": "en"})
    assert r.status_code == 413
    assert r.headers["content-type"] == "application/problem+json"
    assert r.json()["code"] == "request.body_too_large" and r.json()["title"] == "Request too large"
    assert r.headers["x-request-id"]


async def test_a_body_without_a_declared_size_stops_at_the_limit(app: Any) -> None:
    upload = Upload(20 * MAX_BODY_BYTES)
    r = await _post(app, LOGIN, upload)
    assert (r.status_code, r.json()["code"]) == (413, "request.body_too_large")
    assert upload.sent <= MAX_BODY_BYTES + len(CHUNK)


async def test_a_body_at_the_limit_is_still_parsed(app: Any) -> None:
    r = await _post(
        app, LOGIN, b"{".ljust(MAX_BODY_BYTES)
    )  # JSON rusak: baru ketahuan saat di-parse
    assert (r.status_code, r.json()["code"]) == (422, "request.invalid")


@pytest.mark.parametrize("method,path", [("POST", ""), ("PUT", "/" + "0" * 32)])
async def test_views_accept_less_than_the_default(app: Any, method: str, path: str) -> None:
    r = await _post(app, "/api/v1/views" + path, b"{}".ljust(64 * 1024 + 1), method)
    assert (r.status_code, r.json()["code"]) == (413, "request.body_too_large")


async def test_import_reads_past_the_default_and_keeps_its_own_error(app: Any) -> None:
    async def read(request: Request) -> int:
        return len(await _read_body(request))

    app.add_api_route("/read", read, methods=["POST"], max_body_size=SELF_LIMITED)
    assert (await _post(app, "/read", Upload(2 * MAX_BODY_BYTES))).json() == 2 * MAX_BODY_BYTES
    r = await _post(app, "/read", b" " * (5 * MAX_BODY_BYTES))
    assert (r.status_code, r.json()["code"]) == (413, "imx.file_too_large")


def test_only_routes_that_read_a_raw_body_set_their_own_limit(app: Any) -> None:
    """Rute impor baru yang lupa `SELF_LIMITED` tertahan di 1 MiB; rute JSON tidak boleh lolos."""
    raw, own = set(), set()
    for route in api_routes(app):
        key = (route.path_format, *sorted(route.methods or ()))
        body = (route.openapi_extra or {}).get("requestBody", {}).get("content", {})
        if body and "application/json" not in body:
            raw.add(key)
        if route.max_body_size == SELF_LIMITED:
            own.add(key)
    assert raw and own == raw | {("/_local-storage/{key}", "PUT")}  # rute dev, di luar OpenAPI
