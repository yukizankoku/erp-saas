"""`GET /api/v1/tenant/plan` (PostgreSQL+RLS): izin, batas, pemakaian, fail-closed (#169)."""

# ruff: noqa: F811
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.ids import uuid7
from app.core.plans.catalog import ENTITLEMENT_KEYS, PLANS
from app.core.plans.generated_modules import GENERATED_MODULES
from app.modules.iam.provisioning import provision_tenant
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import (
    World,
    add_member,
    build_world,
    new_user,
    tenant_headers,
)
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_currency import currency_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

URL = "/api/v1/tenant/plan"
VIEW = "core.plan.view"


@pytest.fixture
def factory(
    session_factory: Factory,
    iam_tables: None,
    att_tables: None,
    currency_tables: None,
) -> Factory:
    return session_factory


async def _hdr(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World,
    perms: list[str], *, scopes: list[ScopeSpec] | None = None, **extra: str,
) -> dict[str, str]:  # fmt: skip
    user_id, email, *_ = await add_member(
        admin, world.tenant_id, permissions=perms, scope_all=scopes is None, scopes=scopes
    )
    return await tenant_headers(app, client, user_id, email, world.tenant_id, **extra)


async def _set_plan(
    admin: AsyncEngine, tenant_id: UUID, plan: str, status: str,
    *, ends: str | None = None, overrides: str = "{}",
) -> None:  # fmt: skip
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenant_plans (tenant_id, plan_code, status, trial_ends_at, overrides) "
                "VALUES (:t, :p, :s, CAST(CAST(:e AS text) AS timestamptz), CAST(:o AS jsonb)) "
                # Provisioning sudah memasang trial default: timpa baris itu.
                "ON CONFLICT (tenant_id) DO UPDATE SET plan_code = excluded.plan_code, "
                "status = excluded.status, trial_ends_at = excluded.trial_ends_at, "
                "overrides = excluded.overrides"
            ),
            {"t": tenant_id, "p": plan, "s": status, "e": ends, "o": overrides},
        )


async def _attachment(
    admin: AsyncEngine, world: World, size: int, status: str,
    *, age_hours: int = 0, deleted: bool = False,
) -> None:  # fmt: skip
    attachment_id = uuid7()
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO attachments (id, tenant_id, parent_model, parent_id, storage_key, "
                "filename, size_bytes, uploaded_by, status, content_type, sha256, created_at, "
                "deleted_at) VALUES (:id, :t, 'org.company', :p, :k, 'a.pdf', :n, :u, :s, "
                "'application/pdf', :h, now() - make_interval(hours => :age), "
                "CASE WHEN :d THEN now() END)"
            ),
            {
                "id": attachment_id,
                "t": world.tenant_id,
                "p": world.company_x,
                "k": f"k/{attachment_id}",
                "n": size,
                "u": world.owner_id,
                "s": status,
                "h": "0" * 64,
                "age": age_hours,
                "d": deleted,
            },
        )


async def test_requires_token_and_permission(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    assert (await client.get(URL)).status_code == 401
    other = await _hdr(app, client, admin_engine, world, ["org.company.view"])
    denied = await client.get(URL, headers=other)
    assert (denied.status_code, denied.json()["code"]) == (403, "permission.denied")


async def test_provisioned_tenant_starts_on_trial(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    # Paket default tenant hasil provisioning (keputusan PO 26 Des 2026): trial. Tenant `world`
    # memakai paket tanpa batas (fixture), jadi tenant baru di-provision di sini.
    owner_id, email = await new_user(admin_engine)
    async with AsyncSession(admin_engine) as session:
        tenant = await provision_tenant(
            session, name="T", slug=f"t-{uuid7().hex}", owner_user_id=owner_id
        )
        tenant_id = tenant.id
        await session.commit()
    headers = await tenant_headers(app, client, owner_id, email, tenant_id)
    body = (await client.get(URL, headers=headers)).json()
    assert (body["plan_code"], body["status"]) == ("trial", "trial")
    async with admin_engine.connect() as conn:
        days = await conn.scalar(
            text("SELECT trial_ends_at - updated_at FROM tenant_plans WHERE tenant_id = :t"),
            {"t": tenant_id},
        )
    assert days == PLANS["trial"].trial_duration


async def test_tenant_without_plan_row_fails_closed(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    headers = await _hdr(app, client, admin_engine, world, [VIEW])  # sebelum paket dihapus
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM tenant_plans WHERE tenant_id = :t"), {"t": world.tenant_id}
        )
    response = await client.get(URL, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["plan_code"], body["status"], body["trial_ends_at"]) == (None, "read_only", None)
    assert body["limits"] == {k: ([] if k == "modules" else 0) for k in ENTITLEMENT_KEYS}
    assert body["usage"]["companies"] == 2  # pemakaian tetap nyata


async def test_unlimited_is_null(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    await _set_plan(admin_engine, world.tenant_id, "enterprise", "active")
    headers = await _hdr(app, client, admin_engine, world, [VIEW])
    body = (await client.get(URL, headers=headers)).json()
    assert (body["plan_code"], body["status"]) == ("enterprise", "active")
    modules = sorted(GENERATED_MODULES)
    assert body["limits"] == {k: (modules if k == "modules" else None) for k in ENTITLEMENT_KEYS}


async def test_expired_trial_effective_status_and_overrides_not_exposed(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    await _set_plan(
        admin_engine, world.tenant_id, "trial", "trial", ends="2020-01-01T00:00:00Z",
        overrides='{"max_users": 7, "secret_note": "internal"}',
    )  # fmt: skip
    headers = await _hdr(app, client, admin_engine, world, [VIEW])
    response = await client.get(URL, headers=headers)
    body = response.json()
    assert (body["plan_code"], body["status"]) == ("trial", "read_only")
    assert body["trial_ends_at"].startswith("2020-01-01")
    assert body["limits"]["max_users"] == 7
    assert body["limits"]["max_companies"] == PLANS["trial"].entitlements.max_companies
    assert set(body) == {"plan_code", "status", "trial_ends_at", "limits", "usage"}
    assert "secret_note" not in response.text and "overrides" not in response.text


async def test_usage_is_tenant_wide_and_counts_only_live_rows(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    other = await build_world(admin_engine)  # tenant lain: tak boleh ikut terhitung
    await _attachment(admin_engine, other, 9_999, "ready")
    await add_member(admin_engine, other.tenant_id)
    await add_member(admin_engine, world.tenant_id, status="inactive")  # tidak dihitung
    async with admin_engine.begin() as conn:  # satu gudang di Recycle Bin
        await conn.execute(
            text("UPDATE warehouses SET deleted_at = now() WHERE id = :i"), {"i": world.wh_x}
        )
    await _attachment(admin_engine, world, 100, "ready")
    await _attachment(admin_engine, world, 20, "pending")
    await _attachment(admin_engine, world, 1_000, "pending", age_hours=48)  # kedaluwarsa
    await _attachment(admin_engine, world, 2_000, "rejected")
    await _attachment(admin_engine, world, 4_000, "ready", deleted=True)
    # Pemanggil ber-scope sempit (cabang A) + company aktif tetap melihat angka seluruh tenant.
    headers = await _hdr(
        app, client, admin_engine, world, [VIEW],
        scopes=[ScopeSpec(company_id=world.company_x, branch_id=world.branch_a)],
        **{"X-Company-Id": str(world.company_x)},
    )  # fmt: skip
    response = await client.get(URL, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["usage"] == {
        "users": 2,  # owner + pemanggil
        "companies": 2,
        "branches": 2,
        "warehouses": 2,
        "attachment_bytes": 120,
    }


@pytest.mark.parametrize(
    ("usage_key", "table", "target"),
    [
        ("companies", "companies", "company_y"),
        ("branches", "branches", "branch_b"),
        ("users", "iam_memberships", None),
    ],
)
async def test_soft_deleted_rows_are_not_counted(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World,
    usage_key: str, table: str, target: str | None,
) -> None:  # fmt: skip
    headers = await _hdr(app, client, admin_engine, world, [VIEW])
    _, _, member_id, _ = await add_member(admin_engine, world.tenant_id)
    row_id = member_id if target is None else getattr(world, target)
    before = (await client.get(URL, headers=headers)).json()["usage"]
    async with admin_engine.begin() as conn:
        result = await conn.execute(
            text(f"UPDATE {table} SET deleted_at = now() WHERE id = :i"),  # noqa: S608
            {"i": row_id},
        )
        assert result.rowcount == 1
    after = (await client.get(URL, headers=headers)).json()["usage"]
    assert after == {**before, usage_key: before[usage_key] - 1}
