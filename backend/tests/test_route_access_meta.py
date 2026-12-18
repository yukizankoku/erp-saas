"""Meta-test deklarasi akses rute (ADR 0008 §7): setiap rute wajib tepat satu penanda akses."""

from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends, FastAPI, WebSocket
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts

from app.core.iam.markers import (
    ACCESS_ATTR,
    AUTHENTICATED,
    MEMBER,
    PERMISSION,
    PERMISSION_ATTR,
    public_endpoint,
)
from app.core.iam.registry import registry
from app.framework.attachments.errors import ParentForbidden
from app.main import create_app
from app.modules.auth.controllers import get_current_principal, get_principal_allow_setup
from app.modules.auth.services import Principal
from app.modules.iam.access import authenticated_only, require_permission


def _walk(dependant: Dependant) -> Iterator[Dependant]:
    for dep in dependant.dependencies:
        yield dep
        yield from _walk(dep)


def api_routes(app: FastAPI) -> list[RouteContext]:
    """Semua `APIRoute` efektif (termasuk router ter-include dengan prefix & dependency-nya)."""
    return [
        rc
        for rc in iter_route_contexts(app.router.routes)
        if isinstance(rc.original_route, APIRoute)
    ]


# Rute non-`APIRoute` yang sengaja tanpa penanda akses (path → alasan). Tambah hanya dengan
# alasan tertulis; WebSocket, Mount, dan `add_route` lain otomatis dianggap pelanggaran.
NON_API_ROUTE_ALLOWLIST: dict[str, str] = {
    "/api/v1/openapi.json": "skema OpenAPI bawaan FastAPI",
    "/api/v1/docs": "Swagger UI bawaan FastAPI",
    "/docs/oauth2-redirect": "redirect OAuth2 Swagger UI bawaan FastAPI",
}


# Dependency penutup (selalu menolak) untuk rute yang dibuat sebelum RBAC ada. Rute yang
# memakainya boleh tanpa penanda akses sampai diganti `require_permission`. Tambah hanya dengan
# issue tindak lanjut.
# Kosong sejak lampiran memakai `require_permission` (#71).
FAIL_CLOSED_PLACEHOLDERS: dict[object, str] = {}


def _fail_closed(route: RouteContext) -> bool:
    return any(dep.call in FAIL_CLOSED_PLACEHOLDERS for dep in _walk(route.dependant))


def undeclared_non_api_routes(app: FastAPI) -> list[str]:
    """Rute efektif yang bukan `APIRoute` dan tidak di-allowlist (lolos dari meta-test akses)."""
    return [
        f"{type(rc.original_route).__name__} {rc.path}"
        for rc in iter_route_contexts(app.router.routes)
        if not isinstance(rc.original_route, APIRoute)
        and (rc.path or "") not in NON_API_ROUTE_ALLOWLIST
    ]


def route_markers(route: RouteContext) -> list[tuple[str, str | None]]:
    """Penanda akses (jenis, kode permission) yang ditemukan di pohon dependency rute."""
    found = []
    for dep in _walk(route.dependant):
        kind = getattr(dep.call, ACCESS_ATTR, None)
        if kind is not None:
            found.append((kind, getattr(dep.call, PERMISSION_ATTR, None)))
    return found


# Rute yang boleh memakai `SetupPrincipal`/`get_principal_allow_setup` langsung (tanpa 403
# `auth.mfa_setup_required`): hanya akun/MFA bagi user wajib-MFA yang belum mendaftar (ADR 0007).
# Tambah hanya dengan alasan tertulis & review keamanan. Batasan: hanya dependency yang terdaftar
# lewat `Depends`/`Annotated` yang terdeteksi; dependency kustom yang memanggil `authenticate()`
# atau `get_principal_allow_setup` secara imperatif (tanpa `Depends`) tidak terlihat meta-test ini.
SETUP_PRINCIPAL_ALLOWLIST: dict[tuple[str, str], str] = {
    ("POST", "/api/v1/auth/logout"): "keluar sesi",
    ("GET", "/api/v1/auth/me"): "profil akun sendiri",
    ("PATCH", "/api/v1/auth/me"): "ubah profil sendiri (nama, bahasa, zona waktu)",
    ("GET", "/api/v1/auth/mfa/status"): "status MFA sendiri",
    ("POST", "/api/v1/auth/mfa/totp/setup"): "pendaftaran MFA",
    ("POST", "/api/v1/auth/mfa/totp/activate"): "aktivasi MFA",
}


def _walk_outside_current_principal(dependant: Dependant) -> Iterator[Dependant]:
    """Seperti `_walk`, tetapi tidak menelusuri ke dalam `get_current_principal` (yang memang
    membungkus `get_principal_allow_setup` lalu menolak user yang belum mendaftar MFA)."""
    for dep in dependant.dependencies:
        yield dep
        if dep.call is not get_current_principal:
            yield from _walk_outside_current_principal(dep)


def _uses_principal(route: RouteContext) -> bool:
    return any(dep.call is get_current_principal for dep in _walk(route.dependant)) or (
        _uses_setup_principal(route)
    )


def _uses_setup_principal(route: RouteContext) -> bool:
    return any(
        dep.call is get_principal_allow_setup
        for dep in _walk_outside_current_principal(route.dependant)
    )


def setup_principal_violations(app: FastAPI) -> list[str]:
    """Rute di luar allowlist yang memakai `SetupPrincipal` langsung (melewati gerbang MFA)."""
    return [
        f"{method} {rc.path}: SetupPrincipal di luar SETUP_PRINCIPAL_ALLOWLIST"
        for rc in api_routes(app)
        if _uses_setup_principal(rc)
        for method in sorted(rc.methods or ())
        if (method, rc.path or "") not in SETUP_PRINCIPAL_ALLOWLIST
    ]


def access_violations(app: FastAPI) -> list[str]:
    problems: list[str] = []
    for route in api_routes(app):
        label = f"{','.join(sorted(route.methods or ()))} {route.path}"
        markers = route_markers(route)
        if not markers and _fail_closed(route):
            continue
        if len(markers) != 1:
            problems.append(f"{label}: {len(markers)} penanda akses (wajib tepat 1)")
            continue
        kind, code = markers[0]
        if kind == PERMISSION and (code is None or not registry.is_registered(code)):
            problems.append(f"{label}: permission {code!r} tidak terdaftar")
        if kind == MEMBER:
            dep = next(d for d in _walk(route.dependant) if getattr(d.call, ACCESS_ATTR, None))
            if "_load_grant" not in getattr(dep.call, "__code__", None).co_names:  # type: ignore[union-attr]
                problems.append(f"{label}: rute member wajib melewati `_load_grant`")
        if kind == AUTHENTICATED and not _uses_principal(route):
            problems.append(f"{label}: authenticated_only tanpa CurrentPrincipal")
    return problems


def test_every_app_route_declares_exactly_one_access_marker() -> None:
    app = create_app()
    assert len(api_routes(app)) >= 10  # auth, health, internal
    assert access_violations(app) == []
    assert undeclared_non_api_routes(app) == []  # tanpa WebSocket/Mount/add_route liar


def test_setup_principal_only_on_allowlisted_routes() -> None:
    app = create_app()
    assert setup_principal_violations(app) == []
    used = {
        (m, rc.path)
        for rc in api_routes(app)
        if _uses_setup_principal(rc)
        for m in rc.methods or ()
    }
    assert used == set(SETUP_PRINCIPAL_ALLOWLIST)  # allowlist tidak boleh basi


def test_meta_test_flags_setup_principal_outside_allowlist() -> None:
    app = FastAPI()

    @app.get("/sneaky", dependencies=[Depends(authenticated_only)])
    async def sneaky(_: Annotated[Principal, Depends(get_principal_allow_setup)]) -> None: ...

    @app.get("/gated", dependencies=[Depends(authenticated_only)])
    async def gated(_: Annotated[Principal, Depends(get_current_principal)]) -> None: ...

    assert setup_principal_violations(app) == [
        "GET /sneaky: SetupPrincipal di luar SETUP_PRINCIPAL_ALLOWLIST"
    ]
    assert access_violations(app) == []


def test_meta_test_detects_unmarked_and_double_marked_routes() -> None:
    app = FastAPI()
    router = APIRouter()

    @router.get("/open")
    async def open_() -> None: ...

    @router.get("/both", dependencies=[Depends(public_endpoint)])
    async def both(_: str = Depends(require_permission("org.company.view"))) -> None: ...

    @router.get("/auth-only", dependencies=[Depends(authenticated_only)])
    async def auth_only() -> None: ...  # tanpa CurrentPrincipal

    @router.get("/ok", dependencies=[Depends(public_endpoint)])
    async def ok() -> None: ...

    app.include_router(router)
    problems = access_violations(app)
    assert [p.split(":")[0] for p in problems] == ["GET /open", "GET /both", "GET /auth-only"]
    assert "0 penanda" in problems[0] and "2 penanda" in problems[1]
    assert "tanpa CurrentPrincipal" in problems[2]


def test_meta_test_flags_unregistered_permission_marker() -> None:
    app = FastAPI()

    async def fake() -> None: ...

    setattr(fake, ACCESS_ATTR, PERMISSION)
    setattr(fake, PERMISSION_ATTR, "ghost.menu.view")

    @app.get("/ghost", dependencies=[Depends(fake)])
    async def ghost() -> None: ...

    assert access_violations(app) == ["GET /ghost: permission 'ghost.menu.view' tidak terdaftar"]


def test_internal_router_is_marked_internal_secret() -> None:
    app = create_app()
    routes = [r for r in api_routes(app) if (r.path or "").startswith("/api/internal")]
    assert routes and all(route_markers(r) == [("internal_secret", None)] for r in routes)


def test_meta_test_flags_websocket_mount_and_add_route() -> None:
    from starlette.responses import PlainTextResponse
    from starlette.routing import Mount

    app = FastAPI()

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None: ...

    app.mount("/static", FastAPI())
    app.router.routes.append(Mount("/m", app=FastAPI()))
    app.add_route("/raw", lambda request: PlainTextResponse("x"))
    found = undeclared_non_api_routes(app)
    assert any(f.endswith("/ws") for f in found)
    assert any("/static" in f for f in found) and any(f.endswith("/raw") for f in found)
    NON_API_ROUTE_ALLOWLIST["/raw"] = "uji"
    try:
        assert not any(f.endswith("/raw") for f in undeclared_non_api_routes(app))
    finally:
        del NON_API_ROUTE_ALLOWLIST["/raw"]


async def test_fail_closed_placeholders_always_deny() -> None:
    for dependency in FAIL_CLOSED_PLACEHOLDERS:
        with pytest.raises(ParentForbidden):
            await anext(dependency())  # type: ignore[operator]
