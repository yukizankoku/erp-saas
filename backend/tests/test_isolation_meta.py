"""Meta-test cakupan isolasi: rute tanpa spesifikasi/pengecualian = CI merah (PRD §10.7)."""

from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI

from app.core.iam.markers import public_endpoint
from app.main import create_app
from app.modules.iam.access import AccessContext, require_permission
from tests.isolation.harness import (
    Call,
    IsolationSpec,
    Mode,
    coverage,
    inventory,
    isolation_gaps,
)
from tests.isolation.specs import EXEMPT, SPECS


def test_every_production_route_has_isolation_spec_or_justified_exemption() -> None:
    app = create_app()
    assert isolation_gaps(app, SPECS, EXEMPT) == []
    total, specced, exempt = coverage(app, SPECS, EXEMPT)
    assert total >= 20 and specced + exempt == total  # cakupan 100%


def test_exemptions_have_reasons_and_never_cover_permission_routes() -> None:
    assert all(reason.strip() for reason in EXEMPT.values())
    kinds = inventory(create_app())
    assert not [k for k in EXEMPT if kinds[k][0] == "permission"]


def _app_with_dummy_routes() -> FastAPI:
    app = create_app()
    router = APIRouter(prefix="/dummy")

    @router.get("/guarded")
    async def guarded(
        _: Annotated[AccessContext, Depends(require_permission("org.company.view"))],
    ) -> list[str]:
        return []

    @router.get("/unguarded")
    async def unguarded() -> list[str]:
        return []

    @router.get("/public", dependencies=[Depends(public_endpoint)])
    async def open_() -> list[str]:
        return []

    app.include_router(router)
    return app


def test_new_endpoint_without_spec_or_exemption_fails_coverage() -> None:
    gaps = isolation_gaps(_app_with_dummy_routes(), SPECS, EXEMPT)
    assert sorted(g.split(":")[0] for g in gaps) == [
        "GET /dummy/guarded",
        "GET /dummy/public",
        "GET /dummy/unguarded",
    ]
    assert all("tanpa spesifikasi isolasi" in g for g in gaps)


def test_permission_route_cannot_be_exempted_and_exemption_needs_reason() -> None:
    app = _app_with_dummy_routes()
    exempt = {
        **EXEMPT,
        ("GET", "/dummy/guarded"): "pura-pura aman",
        ("GET", "/dummy/public"): "  ",
        ("GET", "/dummy/unguarded"): "tanpa penanda tetap tidak boleh",
    }
    gaps = isolation_gaps(app, SPECS, exempt)
    assert any("/dummy/guarded: rute permission tidak boleh dikecualikan" in g for g in gaps)
    assert any("/dummy/public: pengecualian tanpa justifikasi" in g for g in gaps)
    assert any("/dummy/unguarded: rute tanpa penanda tidak boleh" in g for g in gaps)


def test_spec_must_match_route_and_stale_entries_fail() -> None:
    app = _app_with_dummy_routes()

    async def seed(_: object) -> Call:  # pragma: no cover - tidak dijalankan
        raise AssertionError

    specs = {
        **SPECS,
        ("GET", "/dummy/guarded"): IsolationSpec(seed=seed),  # sah
        ("GET", "/dummy/public"): IsolationSpec(seed=seed),  # tenant tapi rute publik
        ("GET", "/dummy/unguarded"): IsolationSpec(mode=Mode.DENY_ALL),  # sah (fail-closed)
        ("GET", "/dummy/ghost"): IsolationSpec(seed=seed),  # yatim
    }
    gaps = isolation_gaps(app, specs, EXEMPT)
    assert any("/dummy/public: mode tenant wajib rute `permission`" in g for g in gaps)
    assert any("/dummy/ghost: spesifikasi/pengecualian yatim" in g for g in gaps)
    assert not any("/dummy/guarded" in g for g in gaps)
    assert any("/dummy/unguarded: mode deny_all hanya" in g for g in gaps)
    assert IsolationSpec(seed=seed, mode=Mode.TENANT).seed is seed
    assert isolation_gaps(app, {("GET", "/dummy/guarded"): IsolationSpec()}, {}) != []


def test_mutating_spec_requires_intact_and_deny_all_only_for_fail_closed() -> None:
    app = _app_with_dummy_routes()

    @app.delete("/dummy/del", dependencies=[Depends(require_permission("org.company.view"))])
    async def delete() -> None: ...

    async def seed(_: object) -> Call:  # pragma: no cover
        raise AssertionError

    specs = {
        **SPECS,
        ("DELETE", "/dummy/del"): IsolationSpec(seed=seed),
        ("GET", "/dummy/unguarded"): IsolationSpec(mode=Mode.DENY_ALL),  # bukan fail-closed
    }
    gaps = isolation_gaps(app, specs, EXEMPT)
    assert any("/dummy/del: rute DELETE wajib `intact`" in g for g in gaps)
    assert any("/dummy/unguarded: mode deny_all hanya" in g for g in gaps)
