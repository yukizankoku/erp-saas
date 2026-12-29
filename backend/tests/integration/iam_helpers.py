"""Helper test IAM: seed tenant/user/role/scope dan token ber-`tid` (ADR 0008 §4)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.ids import uuid7
from app.core.ports.providers import get_access_token_codec
from app.core.tenancy.context import tenant_context
from app.modules.auth.services import create_user
from app.modules.iam import services
from app.modules.iam.provisioning import provision_tenant
from app.modules.org.schemas import BranchCreate, CompanyCreate, WarehouseCreate
from app.modules.org.services import BranchService, CompanyService, WarehouseService
from tests.integration.conftest import unlimited_plan

PASSWORD = "kata sandi yang panjang 1"


def issue_tenant_token(app: Any, user_id: UUID, session_id: UUID, tenant_id: UUID) -> str:
    """Access token ber-`tid` untuk `sid` yang sama, lewat codec aplikasi (login produksi belum)."""
    codec = app.dependency_overrides.get(get_access_token_codec, get_access_token_codec)()
    return str(codec.issue(user_id, session_id, tenant_id=tenant_id))


@asynccontextmanager
async def tenant_session(admin: AsyncEngine, tenant_id: UUID) -> AsyncIterator[AsyncSession]:
    """Sesi superuser dalam konteks tenant tanpa scope (seed/kode sistem)."""
    async with AsyncSession(admin) as session:
        with tenant_context(tenant_id):
            yield session


@asynccontextmanager
async def app_session(factory: Any, tenant_id: UUID) -> AsyncIterator[AsyncSession]:
    """Sesi role aplikasi (RLS aktif) dalam konteks tenant."""
    async with factory() as session:
        with tenant_context(tenant_id):
            yield session


async def new_user(admin: AsyncEngine) -> tuple[UUID, str]:
    email = f"user-{uuid7().hex}@example.com"
    async with AsyncSession(admin) as session:
        user = await create_user(
            session, email=email, password=PASSWORD, full_name="U", email_verified=True
        )
        user_id = user.id
        await session.commit()
    return user_id, email


async def login_session_id(app: Any, client: httpx.AsyncClient, email: str) -> UUID:
    """Login normal (tanpa `tid`); kembalikan `sid` sesi baru."""
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    codec = app.dependency_overrides.get(get_access_token_codec, get_access_token_codec)()
    return UUID(str(codec.decode(response.json()["access_token"]).session_id))


async def tenant_headers(
    app: Any, client: httpx.AsyncClient, user_id: UUID, email: str, tenant_id: UUID, **extra: str
) -> dict[str, str]:
    sid = await login_session_id(app, client, email)
    token = issue_tenant_token(app, user_id, sid, tenant_id)
    return {"Authorization": f"Bearer {token}", **extra}


class World:
    """Satu tenant ter-provision dengan struktur org: company X (cabang A, B) dan company Y."""

    tenant_id: UUID
    owner_id: UUID
    company_x: UUID
    company_y: UUID
    branch_a: UUID
    branch_b: UUID
    wh_a: UUID
    wh_b: UUID
    wh_x: UUID  # gudang tanpa cabang di company X


async def build_world(admin: AsyncEngine) -> World:
    world = World()
    world.owner_id, _ = await new_user(admin)
    async with AsyncSession(admin) as session:
        tenant = await provision_tenant(
            session, name="T", slug=f"t-{uuid7().hex}", owner_user_id=world.owner_id
        )
        world.tenant_id = tenant.id
        # Fixture tanpa batas (2 company, 3 gudang, banyak member); kuota paket diuji terpisah.
        await unlimited_plan(session, tenant.id)
        with tenant_context(tenant.id, user_id=world.owner_id):
            world.company_x = (await CompanyService(session).create(_company("X"))).id
            world.company_y = (await CompanyService(session).create(_company("Y"))).id
            branches = BranchService(session)
            world.branch_a = (await branches.create(_branch(world.company_x, "A"))).id
            world.branch_b = (await branches.create(_branch(world.company_x, "B"))).id
            wh = WarehouseService(session)
            world.wh_a = (await wh.create(_warehouse(world.company_x, world.branch_a, "WA"))).id
            world.wh_b = (await wh.create(_warehouse(world.company_x, world.branch_b, "WB"))).id
            world.wh_x = (await wh.create(_warehouse(world.company_x, None, "WX"))).id
        await session.commit()
    return world


def _company(code: str) -> CompanyCreate:
    return CompanyCreate(code=code, legal_name=f"PT {code}")


def _branch(company_id: UUID, code: str) -> BranchCreate:
    return BranchCreate(company_id=company_id, code=code, name=f"Cabang {code}")


def _warehouse(company_id: UUID, branch_id: UUID | None, code: str) -> WarehouseCreate:
    return WarehouseCreate(company_id=company_id, branch_id=branch_id, code=code, name=code)


async def add_member(
    admin: AsyncEngine,
    tenant_id: UUID,
    *,
    permissions: list[str] | None = None,
    scope_all: bool = False,
    scopes: list[services.ScopeSpec] | None = None,
    status: str = "active",
) -> tuple[UUID, str, UUID, UUID | None]:
    """User + role kustom (bila `permissions`) + membership → (user, email, member, role)."""
    user_id, email = await new_user(admin)
    async with AsyncSession(admin) as session:
        with tenant_context(tenant_id):
            role_id = None
            if permissions is not None:
                role = await services.RoleRepository(session).create(
                    {"name": f"role-{uuid7().hex[-12:]}", "permissions": sorted(permissions)}
                )
                role_id = role.id
            membership = await services.create_membership(
                session, user_id=user_id, scope_all=scope_all, role_ids=[role_id] if role_id else []
            )
            if scopes:
                await services.set_scopes(
                    session, actor_id=None, membership_id=membership.id, scopes=scopes
                )
            if status != "active":
                await services.set_member_status(
                    session, actor_id=None, membership_id=membership.id, status=status
                )
            member_id = membership.id
        await session.commit()
    return user_id, email, member_id, role_id


async def add_photo(admin: AsyncEngine, user_id: UUID, data: bytes) -> None:
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO user_photos (user_id, data) VALUES (:u, :d)"),
            {"u": user_id, "d": data},
        )
        await conn.execute(
            text("UPDATE users SET photo_updated_at = now() WHERE id = :u"), {"u": user_id}
        )
