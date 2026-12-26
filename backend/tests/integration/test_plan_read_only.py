# ruff: noqa: F811
"""Mode baca-saja paket di HTTP (ADR 0020 §6): `read_only`, `archived`, fail-closed, pemulihan."""

from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.iam_helpers import World
from tests.integration.test_attachments import att_tables  # noqa: F401
from tests.integration.test_auth import Factory, auth_tables  # noqa: F401
from tests.integration.test_currency import currency_tables  # noqa: F401
from tests.integration.test_iam import app, client, iam_tables, world  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_plans_api import VIEW, _hdr, _set_plan


@pytest.fixture
def factory(
    session_factory: Factory,
    iam_tables: None,
    org_tables: None,
    att_tables: None,
    currency_tables: None,
) -> Factory:
    return session_factory


ORG = "/api/v1/org"
COMPANY = {"code": "NEW", "legal_name": "PT Baru"}
ORG_PERMS = ["org.company.view", "org.company.create", "core.notifications.edit", VIEW]


async def _denied(response: httpx.Response) -> None:
    assert (response.status_code, response.json()["code"]) == (403, "plan.read_only"), response.text


async def test_expired_trial_allows_reads_and_personal_settings_only(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, ORG_PERMS)
    await _set_plan(admin_engine, world.tenant_id, "trial", "trial", ends="2020-01-01T00:00:00Z")
    assert (await client.get(f"{ORG}/companies", headers=h)).status_code == 200
    await _denied(await client.post(f"{ORG}/companies", json=COMPANY, headers=h))
    read_all = await client.post("/api/v1/notifications/read-all", headers=h)
    assert read_all.status_code == 200, read_all.text  # status pribadi, bukan data bisnis
    plan = await client.get("/api/v1/tenant/plan", headers=h)
    assert (plan.status_code, plan.json()["status"]) == (200, "read_only")

    # Izin dicek lebih dulu: tanpa izin tetap `permission.denied`, bukan info paket.
    other = await _hdr(app, client, admin_engine, world, ["org.company.view"])
    no_perm = await client.post(f"{ORG}/companies", json=COMPANY, headers=other)
    assert (no_perm.status_code, no_perm.json()["code"]) == (403, "permission.denied")

    # Upgrade → langsung bisa menulis lagi (tanpa cache lintas request).
    await _set_plan(admin_engine, world.tenant_id, "business", "active")
    created = await client.post(f"{ORG}/companies", json=COMPANY, headers=h)
    assert created.status_code == 201, created.text


@pytest.mark.parametrize("status", ["archived", "purge_pending"])
async def test_archived_tenant_sees_only_the_plan_page(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World, status: str
) -> None:
    h = await _hdr(app, client, admin_engine, world, ORG_PERMS)
    await _set_plan(admin_engine, world.tenant_id, "business", status)
    await _denied(await client.get(f"{ORG}/companies", headers=h))
    await _denied(await client.get("/api/v1/modules/menu", headers=h))  # rute `member`
    await _denied(await client.post("/api/v1/notifications/read-all", headers=h))
    plan = await client.get("/api/v1/tenant/plan", headers=h)
    assert (plan.status_code, plan.json()["status"]) == (200, status)


async def test_tenant_without_plan_is_read_only(
    app: Any, client: httpx.AsyncClient, admin_engine: AsyncEngine, world: World
) -> None:
    h = await _hdr(app, client, admin_engine, world, [*ORG_PERMS, "core.attachments.create"])
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM tenant_plans WHERE tenant_id = :t"), {"t": world.tenant_id}
        )
    assert (await client.get(f"{ORG}/companies", headers=h)).status_code == 200
    await _denied(await client.post(f"{ORG}/companies", json=COMPANY, headers=h))
    await _denied(
        await client.post(
            "/api/v1/attachments/uploads",
            json={
                "parent_model": "org.company",
                "parent_id": str(world.company_x),
                "filename": "a.pdf",
                "size_bytes": 10,
            },
            headers=h,
        )
    )
