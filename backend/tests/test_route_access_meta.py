"""Meta-test deklarasi akses rute (ADR 0008 §7): setiap rute wajib tepat satu penanda akses."""

from collections.abc import Iterator

from fastapi import APIRouter, Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts

from app.core.iam.markers import (
    ACCESS_ATTR,
    AUTHENTICATED,
    PERMISSION,
    PERMISSION_ATTR,
    public_endpoint,
)
from app.core.iam.registry import registry
from app.main import create_app
from app.modules.auth.controllers import get_current_principal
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


def route_markers(route: RouteContext) -> list[tuple[str, str | None]]:
    """Penanda akses (jenis, kode permission) yang ditemukan di pohon dependency rute."""
    found = []
    for dep in _walk(route.dependant):
        kind = getattr(dep.call, ACCESS_ATTR, None)
        if kind is not None:
            found.append((kind, getattr(dep.call, PERMISSION_ATTR, None)))
    return found


def _uses_principal(route: RouteContext) -> bool:
    return any(dep.call is get_current_principal for dep in _walk(route.dependant))


def access_violations(app: FastAPI) -> list[str]:
    problems: list[str] = []
    for route in api_routes(app):
        label = f"{','.join(sorted(route.methods or ()))} {route.path}"
        markers = route_markers(route)
        if len(markers) != 1:
            problems.append(f"{label}: {len(markers)} penanda akses (wajib tepat 1)")
            continue
        kind, code = markers[0]
        if kind == PERMISSION and (code is None or not registry.is_registered(code)):
            problems.append(f"{label}: permission {code!r} tidak terdaftar")
        if kind == AUTHENTICATED and not _uses_principal(route):
            problems.append(f"{label}: authenticated_only tanpa CurrentPrincipal")
    return problems


def test_every_app_route_declares_exactly_one_access_marker() -> None:
    app = create_app()
    assert len(api_routes(app)) >= 10  # auth, health, internal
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
