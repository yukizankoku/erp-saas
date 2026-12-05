"""Jalankan harness isolasi pada PostgreSQL+RLS (PRD §6.4, §10.7).

- `test_production_route_isolation`: semua rute produksi berspesifikasi, diparametrisasi dari
  `tests/isolation/specs.py`. Spesifikasi `xfail` (kebocoran diketahui) → `xfail(strict=True)`.
- Self-check: rute referensi (benar) lulus, dan rute bocor/tanpa scoping pada app salinan GAGAL
  — membuktikan harness benar-benar menangkap kebocoran.
"""

from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

import pytest
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.adapters.mailer import MemoryMailer
from app.core.db import get_session
from app.core.ids import uuid7
from app.core.ports.providers import get_access_token_codec, get_mailer
from app.core.security.tokens import AccessTokenCodec
from app.main import create_app
from app.modules.iam.access import AccessContext, require_permission
from app.modules.org.services import WarehouseService
from tests.integration.iam_helpers import World, build_world
from tests.integration.test_auth import _client, auth_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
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
from tests.isolation.specs import SPECS

Factory = async_sessionmaker[AsyncSession]
WH_VIEW = "org.warehouse.view"


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None) -> Factory:  # noqa: F811
    return session_factory


def _make_app(factory: Factory) -> Any:
    application = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    application.dependency_overrides[get_session] = _session
    application.dependency_overrides[get_mailer] = lambda: MemoryMailer()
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
    return await build_world(admin_engine), await build_world(admin_engine)


def _param(key: RouteKey, spec: IsolationSpec) -> Any:
    marks = [pytest.mark.xfail(reason=spec.xfail, strict=True)] if spec.xfail else []
    return pytest.param(key, spec, id=f"{key[0]} {key[1]}", marks=marks)


@pytest.mark.parametrize(("key", "spec"), [_param(k, s) for k, s in sorted(SPECS.items())])
async def test_production_route_isolation(
    key: RouteKey, spec: IsolationSpec, env: IsoEnv, worlds: tuple[World, World]
) -> None:
    _, code = inventory(env.app)[key]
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
