"""Jalankan harness isolasi pada PostgreSQL+RLS (PRD §6.4, §10.7).

- `test_production_route_isolation`: semua rute produksi berspesifikasi, diparametrisasi dari
  `tests/isolation/specs.py`. Spesifikasi `xfail` (kebocoran diketahui) → `xfail(strict=True)`.
- Self-check: rute referensi (benar) lulus, dan rute bocor/tanpa scoping pada app salinan GAGAL
  — membuktikan harness benar-benar menangkap kebocoran.
"""

from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Annotated, Any, Literal
from uuid import UUID

import pytest
from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.adapters.mailer import MemoryMailer
from app.core.db import get_session
from app.core.ids import uuid7
from app.core.ports.providers import (
    get_access_token_codec,
    get_mailer,
    get_storage,
    get_storage_provider,
)
from app.core.security.tokens import AccessTokenCodec
from app.core.tenancy.context import tenant_context
from app.main import create_app
from app.modules.enablement.controllers import get_module_registry
from app.modules.iam.access import AccessContext, require_member, require_permission
from app.modules.org.repositories import WarehouseRepository
from app.modules.org.schemas import WarehouseCreate
from app.modules.org.services import WarehouseService
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.iam_helpers import World, build_world
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import _client, auth_tables  # noqa: F401
from tests.integration.test_currency import currency_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_module_enablement import mod_tables  # noqa: F401
from tests.integration.test_numbering import seq_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.isolation.generated import enable_generated_modules
from tests.isolation.harness import (
    Call,
    IsoEnv,
    IsolationSpec,
    Mode,
    RouteKey,
    SeedEnv,
    inventory,
    run_isolation,
)
from tests.isolation.specs import ISO_REGISTRY, ISO_STORAGE, SPECS

Factory = async_sessionmaker[AsyncSession]
WH_VIEW = "org.warehouse.view"
DEL = "org.warehouse.delete"


@pytest.fixture
def factory(
    session_factory: Factory,
    iam_tables: None,  # noqa: F811
    mod_tables: None,  # noqa: F811
    att_tables: None,  # noqa: F811
    currency_tables: None,  # noqa: F811
    seq_tables: None,  # noqa: F811
) -> Factory:
    return session_factory


def _make_app(factory: Factory) -> Any:
    application = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    application.dependency_overrides[get_session] = _session
    application.dependency_overrides[get_mailer] = lambda: MemoryMailer()
    application.dependency_overrides[get_storage] = lambda: ISO_STORAGE
    application.dependency_overrides[get_storage_provider] = lambda: lambda: ISO_STORAGE
    application.dependency_overrides[get_module_registry] = lambda: ISO_REGISTRY
    application.dependency_overrides[get_access_token_codec] = lambda: AccessTokenCodec(
        "t" * 48, 900
    )
    return application


@pytest.fixture
async def env(factory: Factory, admin_engine: AsyncEngine) -> AsyncIterator[IsoEnv]:
    application = _make_app(factory)
    ip = f"10.7.{uuid7().int % 250}.{uuid7().int % 250 + 1}"
    async with _client(application, ip) as client:
        yield IsoEnv(application, client, admin_engine, factory)


@pytest.fixture
async def worlds(admin_engine: AsyncEngine, factory: Factory) -> tuple[World, World]:
    pair = await build_world(admin_engine), await build_world(admin_engine)
    for world in pair:
        await enable_generated_modules(admin_engine, world.tenant_id, APP_TEST_ROLE)
    return pair


def _param(key: RouteKey, spec: IsolationSpec) -> Any:
    marks = [pytest.mark.xfail(reason=spec.xfail, strict=True)] if spec.xfail else []
    return pytest.param(key, spec, id=f"{key[0]} {key[1]}", marks=marks)


@pytest.mark.parametrize(("key", "spec"), [_param(k, s) for k, s in sorted(SPECS.items())])
async def test_production_route_isolation(
    key: RouteKey, spec: IsolationSpec, env: IsoEnv, worlds: tuple[World, World]
) -> None:
    _, code, _ = inventory(env.app)[key]
    assert await run_isolation(env, spec, code, *worlds) == []


# ------------------------------------------------------------------ self-check harness
def _reference_router() -> APIRouter:
    router = APIRouter(prefix="/_iso")
    Session = Annotated[AsyncSession, Depends(get_session)]
    View = Annotated[AccessContext, Depends(require_permission(WH_VIEW))]

    @router.get("/warehouses/{warehouse_id}")
    async def scoped(warehouse_id: UUID, _: View, session: Session) -> str:
        return str((await WarehouseService(session).get(warehouse_id)).id)  # 404 lintas tenant

    @router.get("/leaky/{warehouse_id}")
    async def leaky(warehouse_id: UUID, _: View) -> str:
        return str(warehouse_id)  # tanpa scoping: tenant mana pun melihat id → bocor

    return router


async def _fresh_wh(env: SeedEnv) -> UUID:
    """Gudang BARU di tenant A (seed rute mutasi wajib data segar per panggilan)."""
    async with env.factory() as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id):
            wh = await WarehouseService(session).create(
                WarehouseCreate(
                    company_id=env.world.company_x, branch_id=None, code=uuid7().hex[:12], name="W"
                )
            )
            await session.commit()
            return wh.id


async def _wh_alive(env: SeedEnv, wh_id: UUID) -> bool:
    async with env.admin.connect() as conn:
        return bool(
            await conn.scalar(
                text("SELECT deleted_at IS NULL FROM warehouses WHERE id = :i"), {"i": wh_id}
            )
        )


async def _seed_wh(env: SeedEnv, prefix: str) -> Call:
    return Call("GET", f"{prefix}/{env.world.wh_a}")


async def test_harness_passes_correctly_scoped_route(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    env.app.include_router(_reference_router())
    spec = IsolationSpec(seed=lambda e: _seed_wh(e, "/_iso/warehouses"))
    assert await run_isolation(env, spec, WH_VIEW, *worlds) == []


async def test_harness_catches_route_without_tenant_scoping(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    env.app.include_router(_reference_router())
    spec = IsolationSpec(seed=lambda e: _seed_wh(e, "/_iso/leaky"))
    failures = await run_isolation(env, spec, WH_VIEW, *worlds)
    assert any("tenant B → data A: 200" in f for f in failures), failures


async def test_harness_catches_route_without_permission_check(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    router = APIRouter(prefix="/_iso2")

    @router.get("/open/{warehouse_id}")  # tanpa require_permission (hanya principal)
    async def open_(warehouse_id: UUID) -> str:
        return str(warehouse_id)

    env.app.include_router(router)
    spec = IsolationSpec(seed=lambda e: _seed_wh(e, "/_iso2/open"))
    failures = await run_isolation(env, spec, WH_VIEW, *worlds)
    assert any("tanpa token → 200" in f for f in failures), failures


async def test_harness_deny_all_detects_open_route(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    router = APIRouter(prefix="/_iso3")

    @router.get("/x")
    async def x() -> str:
        return "terbuka"

    env.app.include_router(router)

    async def seed(_: SeedEnv) -> Call:
        return Call("GET", "/_iso3/x")

    failures = await run_isolation(env, IsolationSpec(seed=seed, mode=Mode.DENY_ALL), None, *worlds)
    assert len(failures) == 2


def _delete_router() -> APIRouter:
    router = APIRouter(prefix="/_iso4")
    Session = Annotated[AsyncSession, Depends(get_session)]
    Del = Annotated[AccessContext, Depends(require_permission("org.warehouse.delete"))]

    @router.delete("/scoped/{warehouse_id}", status_code=204)
    async def scoped(warehouse_id: UUID, _: Del, session: Session) -> None:
        service = WarehouseService(session)
        wh = await service.get(warehouse_id)  # 404 lintas tenant (RLS + filter tenant)
        await service.soft_delete(warehouse_id, expected_version=wh.version)
        await session.commit()

    @router.delete("/leaky/{warehouse_id}", status_code=204)
    async def leaky(warehouse_id: UUID, _: Del, request: Request) -> None:
        # Tanpa scoping tenant: koneksi superuser menghapus id mana pun.
        async with request.app.state.iso_admin.begin() as conn:
            await conn.execute(
                text("UPDATE warehouses SET deleted_at = now() WHERE id = :i"), {"i": warehouse_id}
            )

    return router


def _delete_spec(prefix: str) -> IsolationSpec:
    ids: list[UUID] = []

    async def seed(env: SeedEnv) -> Call:
        ids.append(await _fresh_wh(env))
        return Call("DELETE", f"{prefix}/{ids[-1]}")

    async def intact(env: SeedEnv) -> bool:
        return await _wh_alive(env, ids[-1])

    return IsolationSpec(seed=seed, intact=intact)


async def test_harness_passes_scoped_delete_route(env: IsoEnv, worlds: tuple[World, World]) -> None:
    env.app.include_router(_delete_router())
    assert await run_isolation(env, _delete_spec("/_iso4/scoped"), DEL, *worlds) == []


async def test_harness_catches_cross_tenant_delete_leak(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    env.app.include_router(_delete_router())
    env.app.state.iso_admin = env.admin
    failures = await run_isolation(env, _delete_spec("/_iso4/leaky"), DEL, *worlds)
    assert any("tenant B → data A: 204" in f for f in failures), failures
    assert any("data tenant A berubah" in f for f in failures), failures


def _list_router() -> APIRouter:
    router = APIRouter(prefix="/_iso5")
    Session = Annotated[AsyncSession, Depends(get_session)]
    View = Annotated[AccessContext, Depends(require_permission(WH_VIEW))]

    @router.get("/scoped")
    async def scoped(_: View, session: Session) -> dict[str, Any]:
        page = await WarehouseRepository(session).list(page_size=200)
        return {"items": [str(w.id) for w in page.items], "total": len(page.items)}

    @router.get("/leaky")
    async def leaky(_: View, request: Request) -> dict[str, Any]:
        async with request.app.state.iso_admin.connect() as conn:
            rows = (await conn.execute(text("SELECT id FROM warehouses"))).all()
        return {"items": [str(r[0]) for r in rows], "total": len(rows)}

    @router.get("/file")
    async def file(_: View, session: Session) -> PlainTextResponse:
        page = await WarehouseRepository(session).list(page_size=200)
        return PlainTextResponse("\n".join(str(w.id) for w in page.items))

    @router.get("/leaky-file")
    async def leaky_file(_: View, request: Request) -> PlainTextResponse:
        async with request.app.state.iso_admin.connect() as conn:
            rows = (await conn.execute(text("SELECT id FROM warehouses"))).all()
        return PlainTextResponse("\n".join(str(r[0]) for r in rows))

    @router.get("/any-member")
    async def any_member(
        _: Annotated[AccessContext, Depends(require_member())], session: Session
    ) -> dict[str, Any]:
        page = await WarehouseRepository(session).list(page_size=200)
        return {"items": [str(w.id) for w in page.items], "total": len(page.items)}

    @router.get("/not-json")
    async def not_json(_: View) -> PlainTextResponse:
        return PlainTextResponse("bukan json")

    return router


def _list_spec(path: str, mode: Literal["empty", "file"] = "empty") -> IsolationSpec:
    async def seed(env: SeedEnv) -> Call:
        wh = await _fresh_wh(env)
        return Call("GET", path, ids=(str(wh),))

    return IsolationSpec(seed=seed, cross_tenant=mode)


async def test_harness_empty_mode_passes_scoped_list(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    env.app.include_router(_list_router())
    assert await run_isolation(env, _list_spec("/_iso5/scoped"), WH_VIEW, *worlds) == []


async def test_harness_empty_mode_catches_leaky_list(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    env.app.include_router(_list_router())
    env.app.state.iso_admin = env.admin
    failures = await run_isolation(env, _list_spec("/_iso5/leaky"), WH_VIEW, *worlds)
    assert any("memuat id data tenant A" in f for f in failures), failures


async def test_harness_member_route_must_hide_data_from_other_members(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    """Rute tanpa izin atas data satu tenant: aman lintas tenant, tetapi bocor antar-anggota."""
    env.app.include_router(_list_router())
    spec = replace(_list_spec("/_iso5/any-member"), no_permission_status=200)
    failures = await run_isolation(env, spec, None, *worlds)
    assert failures == ["anggota lain di tenant A melihat data yang bukan miliknya"]


async def test_harness_empty_mode_non_json_is_controlled_failure(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    env.app.include_router(_list_router())
    failures = await run_isolation(env, _list_spec("/_iso5/not-json"), WH_VIEW, *worlds)
    assert any("kontrol A tidak memuat id seed" in f for f in failures), failures


async def test_harness_file_mode_catches_leaks_and_empty_files(
    env: IsoEnv, worlds: tuple[World, World]
) -> None:
    env.app.include_router(_list_router())
    env.app.state.iso_admin = env.admin
    assert await run_isolation(env, _list_spec("/_iso5/file", "file"), WH_VIEW, *worlds) == []
    failures = await run_isolation(env, _list_spec("/_iso5/leaky-file", "file"), WH_VIEW, *worlds)
    assert any("berkas B memuat data tenant A" in f for f in failures), failures
    failures = await run_isolation(env, _list_spec("/_iso5/not-json", "file"), WH_VIEW, *worlds)
    assert any("kontrol A tidak memuat teks seed" in f for f in failures), failures
