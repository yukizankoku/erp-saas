# ruff: noqa: F811
"""Integrasi tenant di access token (ADR 0008 §4, #3B) pada PostgreSQL nyata dengan RLS aktif.

Login/switch-tenant/refresh/MFA menerbitkan `tid` setelah cek keanggotaan aktif; `GET /auth/tenants`
memakai policy `self_membership_select`. Aplikasi uji = `create_app()` + router uji `/_t/*`.
"""

from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.ids import uuid7
from app.core.ports.providers import get_access_token_codec
from app.core.tenancy.context import tenant_context
from app.modules.auth.services import Principal
from app.modules.iam import services
from app.modules.iam.tenant_access import list_user_tenants
from app.modules.org.services import create_tenant
from tests.integration.conftest import unlimited_plan
from tests.integration.iam_helpers import PASSWORD, World, add_member, new_user
from tests.integration.test_auth import Factory, _bearer, _login, auth_tables  # noqa: F401
from tests.integration.test_iam import (  # noqa: F401
    EXPORT,
    app,
    client,
    factory,
    iam_tables,
    world,
)
from tests.integration.test_mfa import _code, _reset_step, _verify
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/auth"


def _tid(app: Any, access_token: str) -> UUID | None:
    codec = app.dependency_overrides[get_access_token_codec]()
    claims = codec.decode(access_token)
    return claims.tenant_id  # type: ignore[no-any-return]


def _auth(response: httpx.Response) -> dict[str, str]:
    return _bearer(response)


async def _new_tenant(admin: AsyncEngine, name: str, status: str = "active") -> UUID:
    async with AsyncSession(admin) as session:
        tenant = await create_tenant(session, name=name, slug=f"t-{uuid7().hex}")
        tenant.status = status
        tenant_id = tenant.id
        await unlimited_plan(session, tenant_id)
        await session.commit()
    return tenant_id


async def _join(
    admin: AsyncEngine, tenant_id: UUID, user_id: UUID, *, permissions: list[str] | None = None,
    status: str = "active",
) -> UUID:  # fmt: skip
    async with AsyncSession(admin) as session:
        with tenant_context(tenant_id):
            role_ids = []
            if permissions is not None:
                role = await services.RoleRepository(session).create(
                    {"name": f"role-{uuid7().hex[-12:]}", "permissions": sorted(permissions)}
                )
                role_ids = [role.id]
            membership = await services.create_membership(
                session, user_id=user_id, role_ids=role_ids
            )
            if status != "active":
                await services.set_member_status(
                    session, actor_id=None, membership_id=membership.id, status=status
                )
            member_id = membership.id
        await session.commit()
    return member_id


async def _events(admin: AsyncEngine, email: str, event_type: str) -> list[dict[str, Any]]:
    async with admin.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT e.details FROM security_events e JOIN users u ON u.id = e.user_id "
                "WHERE u.email = :e AND e.event_type = :t ORDER BY e.occurred_at, e.id"
            ),
            {"e": email, "t": event_type},
        )
        return [r[0] for r in rows]


async def _active_tenant(admin: AsyncEngine, email: str) -> list[UUID | None]:
    async with admin.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT s.active_tenant_id FROM auth_sessions s JOIN users u ON u.id = s.user_id "
                "WHERE u.email = :e ORDER BY s.created_at"
            ),
            {"e": email},
        )
        return [r[0] for r in rows]


async def _login_audit(admin: AsyncEngine, tenant_id: UUID, user_id: UUID) -> list[dict[str, Any]]:
    """Baris `audit_log` aksi `login` milik user di satu tenant (#9 B)."""
    async with admin.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT action, entity_type, entity_id, actor_user_id, details, ip, user_agent "
                "FROM audit_log WHERE tenant_id = :t AND actor_user_id = :u AND action = 'login' "
                "ORDER BY occurred_at, id"
            ),
            {"t": tenant_id, "u": user_id},
        )
        return [dict(r) for r in rows.mappings()]


def _assert_denied(response: httpx.Response) -> None:
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "tenant.access_denied"


# ----------------------------------------------------------------------------- login dengan tenant


async def test_login_with_member_tenant_issues_tid_usable_for_permission_endpoint(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    response = await _login(client, email, tenant_id=str(world.tenant_id))
    assert response.status_code == 200, response.text
    assert _tid(app, response.json()["access_token"]) == world.tenant_id
    export = await client.get("/_t/export", headers=_auth(response))
    assert export.status_code == 200, export.text
    assert export.json()["tenant_id"] == str(world.tenant_id)
    assert await _active_tenant(admin_engine, email) == [world.tenant_id]
    events = await _events(admin_engine, email, "tenant.switched")
    assert events == [{"tenant_id": str(world.tenant_id), "via": "login"}]
    (row,) = await _login_audit(admin_engine, world.tenant_id, user_id)
    assert (row["entity_type"], row["entity_id"], row["details"]) == (
        "users",
        user_id,
        {"via": "login"},
    )
    assert row["actor_user_id"] == user_id and row["ip"] and row["user_agent"]


async def test_login_without_tenant_keeps_token_without_tid(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    response = await _login(client, email)
    assert response.status_code == 200
    assert _tid(app, response.json()["access_token"]) is None
    assert await _active_tenant(admin_engine, email) == [None]
    assert await _login_audit(admin_engine, world.tenant_id, user_id) == []


async def test_login_denied_is_identical_for_missing_foreign_inactive_and_disabled_tenant(
    client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    other_tenant = await _new_tenant(admin_engine, "Lain")
    off_tenant = await _new_tenant(admin_engine, "Mati", status="inactive")
    user_id, email = await new_user(admin_engine)
    await _join(admin_engine, off_tenant, user_id)  # member, tetapi tenant nonaktif
    inactive_member = await add_member(admin_engine, world.tenant_id, status="inactive")
    cases = [
        (email, uuid7()),  # tenant tidak ada
        (email, other_tenant),  # bukan member
        (email, off_tenant),  # tenant nonaktif
        (inactive_member[1], world.tenant_id),  # member nonaktif
    ]
    bodies = []
    for who, tenant_id in cases:
        response = await _login(client, who, tenant_id=str(tenant_id))
        _assert_denied(response)
        assert "set-cookie" not in response.headers and "access_token" not in response.text
        bodies.append({k: v for k, v in response.json().items() if k != "instance"})
    assert all(b == bodies[0] for b in bodies)
    # Tidak ada sesi yang lahir dari login yang ditolak.
    assert await _active_tenant(admin_engine, email) == []
    assert await _events(admin_engine, email, "tenant.switched") == []
    assert len(await _events(admin_engine, email, "tenant.access_denied")) == 3
    # Penolakan tidak menulis audit tenant (termasuk member di tenant nonaktif).
    for who_id, tenant_id in ((user_id, off_tenant), (inactive_member[0], world.tenant_id)):
        assert await _login_audit(admin_engine, tenant_id, who_id) == []


# ----------------------------------------------------------------------------- switch-tenant


async def test_switch_tenant_success_and_failure(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    second = await _new_tenant(admin_engine, "Kedua")
    await _join(admin_engine, second, user_id, permissions=[EXPORT])
    foreign = await _new_tenant(admin_engine, "Asing")
    login = await _login(client, email)
    assert _tid(app, login.json()["access_token"]) is None

    switched = await client.post(
        f"{API}/switch-tenant", headers=_auth(login), json={"tenant_id": str(world.tenant_id)}
    )
    assert switched.status_code == 200, switched.text
    assert switched.headers["cache-control"] == "no-store"
    token = switched.json()["access_token"]
    assert switched.json()["expires_in"] == 900 and "refresh_token" not in switched.json()
    assert _tid(app, token) == world.tenant_id
    export = await client.get("/_t/export", headers={"Authorization": f"Bearer {token}"})
    assert export.status_code == 200 and export.json()["tenant_id"] == str(world.tenant_id)

    # Pindah ke tenant kedua memakai token ber-tid; tid berganti.
    again = await client.post(
        f"{API}/switch-tenant",
        headers={"Authorization": f"Bearer {token}"},
        json={"tenant_id": str(second)},
    )
    assert again.status_code == 200
    assert _tid(app, again.json()["access_token"]) == second
    assert await _active_tenant(admin_engine, email) == [second]
    events = await _events(admin_engine, email, "tenant.switched")
    assert events == [
        {"tenant_id": str(world.tenant_id), "via": "switch"},
        {"tenant_id": str(second), "via": "switch", "from_tenant_id": str(world.tenant_id)},
    ]
    # Audit tenant tujuan: aksi `login` via switch; tenant asal tidak bocor ke tenant tujuan.
    assert [r["details"] for r in await _login_audit(admin_engine, world.tenant_id, user_id)] == [
        {"via": "switch"}
    ]
    assert [r["details"] for r in await _login_audit(admin_engine, second, user_id)] == [
        {"via": "switch"}
    ]

    # Gagal: bukan member / tidak ada → 403 identik; tenant aktif sesi tidak berubah.
    for tenant_id in (foreign, uuid7()):
        denied = await client.post(
            f"{API}/switch-tenant", headers=_auth(login), json={"tenant_id": str(tenant_id)}
        )
        _assert_denied(denied)
    assert await _active_tenant(admin_engine, email) == [second]
    assert await _login_audit(admin_engine, foreign, user_id) == []  # ditolak → tanpa audit


async def test_switch_tenant_requires_authentication_and_valid_body(
    client: httpx.AsyncClient, world: World
) -> None:
    unauth = await client.post(f"{API}/switch-tenant", json={"tenant_id": str(world.tenant_id)})
    assert unauth.status_code == 401
    other = await client.get(f"{API}/tenants")
    assert other.status_code == 401


async def test_switch_tenant_denies_deactivated_member_and_inactive_tenant(
    client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, member_id, _ = await add_member(
        admin_engine, world.tenant_id, permissions=[EXPORT]
    )
    off = await _new_tenant(admin_engine, "Mati", status="inactive")
    await _join(admin_engine, off, user_id)
    login = await _login(client, email)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE iam_memberships SET status = 'inactive' WHERE id = :m"), {"m": member_id}
        )
    for tenant_id in (world.tenant_id, off):
        denied = await client.post(
            f"{API}/switch-tenant", headers=_auth(login), json={"tenant_id": str(tenant_id)}
        )
        _assert_denied(denied)


# ----------------------------------------------------------------------------- refresh


async def test_refresh_keeps_tid_then_drops_it_when_membership_is_lost(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    _, email, member_id, _ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    login = await _login(client, email, tenant_id=str(world.tenant_id), client="mobile")
    assert login.status_code == 200, login.text
    refresh_token = login.json()["refresh_token"]

    first = await client.post(f"{API}/refresh", json={"refresh_token": refresh_token})
    assert first.status_code == 200, first.text
    assert _tid(app, first.json()["access_token"]) == world.tenant_id
    assert (await client.get("/_t/export", headers=_auth(first))).status_code == 200

    async with admin_engine.begin() as conn:  # member dinonaktifkan
        await conn.execute(
            text("UPDATE iam_memberships SET status = 'inactive' WHERE id = :m"), {"m": member_id}
        )
    second = await client.post(
        f"{API}/refresh", json={"refresh_token": first.json()["refresh_token"]}
    )
    assert second.status_code == 200, second.text  # fail-closed, bukan error refresh
    assert _tid(app, second.json()["access_token"]) is None
    assert await _active_tenant(admin_engine, email) == [None]
    denied = await client.get("/_t/export", headers=_auth(second))
    assert denied.status_code == 403 and denied.json()["code"] == "tenant.not_selected"
    cleared = await _events(admin_engine, email, "tenant.cleared")
    assert cleared == [{"tenant_id": str(world.tenant_id), "reason": "membership_lost"}]

    # Sesi tetap hidup tanpa tenant: refresh berikutnya tetap tanpa tid.
    third = await client.post(
        f"{API}/refresh", json={"refresh_token": second.json()["refresh_token"]}
    )
    assert third.status_code == 200 and _tid(app, third.json()["access_token"]) is None


async def test_refresh_drops_tid_when_tenant_becomes_inactive(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    tenant = await _new_tenant(admin_engine, "Akan Mati")
    user_id, email = await new_user(admin_engine)
    await _join(admin_engine, tenant, user_id)
    login = await _login(client, email, tenant_id=str(tenant), client="mobile")
    assert _tid(app, login.json()["access_token"]) == tenant
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tenants SET status = 'inactive' WHERE id = :t"), {"t": tenant}
        )
    refreshed = await client.post(
        f"{API}/refresh", json={"refresh_token": login.json()["refresh_token"]}
    )
    assert refreshed.status_code == 200
    assert _tid(app, refreshed.json()["access_token"]) is None


async def test_refresh_after_switch_uses_switched_tenant(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    _, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    login = await _login(client, email, client="mobile")
    switched = await client.post(
        f"{API}/switch-tenant", headers=_auth(login), json={"tenant_id": str(world.tenant_id)}
    )
    assert switched.status_code == 200
    refreshed = await client.post(
        f"{API}/refresh", json={"refresh_token": login.json()["refresh_token"]}
    )
    assert _tid(app, refreshed.json()["access_token"]) == world.tenant_id


# ------------------------------------------------------------------ MFA (issue #72 item 1)


async def _enroll_with_token(
    client: httpx.AsyncClient, email: str, admin: AsyncEngine, tenant_id: UUID | None
) -> tuple[str, str]:
    """Login (opsional ber-tenant) → setup → activate; kembalikan (secret, token hasil aktivasi)."""
    extra = {"tenant_id": str(tenant_id)} if tenant_id else {}
    login = await _login(client, email, **extra)
    assert login.status_code == 200, login.text
    setup = await client.post(
        f"{API}/mfa/totp/setup", headers=_auth(login), json={"password": PASSWORD}
    )
    secret = setup.json()["secret"]
    activate = await client.post(
        f"{API}/mfa/totp/activate",
        headers=_auth(login),
        json={"password": PASSWORD, "code": _code(secret)},
    )
    assert activate.status_code == 200, activate.text
    await _reset_step(admin, email)
    return secret, str(activate.json()["access_token"])


async def test_mfa_activation_keeps_tid_from_session(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    _, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    _, token = await _enroll_with_token(client, email, admin_engine, world.tenant_id)
    assert _tid(app, token) == world.tenant_id
    export = await client.get("/_t/export", headers={"Authorization": f"Bearer {token}"})
    assert export.status_code == 200, export.text


async def test_mfa_activation_without_tenant_stays_without_tid(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    _, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    _, token = await _enroll_with_token(client, email, admin_engine, None)
    assert _tid(app, token) is None


async def test_mfa_login_carries_tenant_through_challenge(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    secret, _ = await _enroll_with_token(client, email, admin_engine, None)
    login = await _login(client, email, tenant_id=str(world.tenant_id))
    assert login.status_code == 200 and login.json()["mfa_required"] is True
    verified = await _verify(client, login.json()["mfa_token"], code=_code(secret, 1))
    assert verified.status_code == 200, verified.text
    assert _tid(app, verified.json()["access_token"]) == world.tenant_id
    export = await client.get("/_t/export", headers=_auth(verified))
    assert export.status_code == 200, export.text
    assert world.tenant_id in await _active_tenant(admin_engine, email)
    events = await _events(admin_engine, email, "tenant.switched")
    assert events[-1] == {"tenant_id": str(world.tenant_id), "via": "login"}
    assert [r["details"] for r in await _login_audit(admin_engine, world.tenant_id, user_id)] == [
        {"via": "login"}
    ]


async def test_mfa_login_rechecks_membership_when_token_is_issued(
    client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, member_id, _ = await add_member(
        admin_engine, world.tenant_id, permissions=[EXPORT]
    )
    secret, _ = await _enroll_with_token(client, email, admin_engine, None)
    foreign = await _new_tenant(admin_engine, "Asing")

    # Bukan member sejak awal: challenge tetap terbit (tanpa oracle), 403 setelah faktor kedua.
    challenge = await _login(client, email, tenant_id=str(foreign))
    assert challenge.status_code == 200
    denied = await _verify(client, challenge.json()["mfa_token"], code=_code(secret, 1))
    _assert_denied(denied)
    assert "set-cookie" not in denied.headers and "access_token" not in denied.text

    # Member dinonaktifkan di antara login dan verifikasi.
    await _reset_step(admin_engine, email)
    challenge = await _login(client, email, tenant_id=str(world.tenant_id))
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE iam_memberships SET status = 'inactive' WHERE id = :m"), {"m": member_id}
        )
    denied = await _verify(client, challenge.json()["mfa_token"], code=_code(secret, 1))
    _assert_denied(denied)
    assert await _login_audit(admin_engine, world.tenant_id, user_id) == []
    assert await _login_audit(admin_engine, foreign, user_id) == []


# ----------------------------------------------------------------------------- GET /auth/tenants


async def test_list_tenants_returns_only_own_active_memberships(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_a, email_a = await new_user(admin_engine)
    user_b, email_b = await new_user(admin_engine)
    t1 = await _new_tenant(admin_engine, "Alfa")
    t2 = await _new_tenant(admin_engine, "Beta")
    t_member_off = await _new_tenant(admin_engine, "Member Mati")
    t_tenant_off = await _new_tenant(admin_engine, "Tenant Mati", status="inactive")
    t_only_b = await _new_tenant(admin_engine, "Hanya B")
    for tenant in (t1, t2, t_tenant_off):
        await _join(admin_engine, tenant, user_a)
    await _join(admin_engine, t_member_off, user_a, status="inactive")
    await _join(admin_engine, t1, user_b)
    await _join(admin_engine, t_only_b, user_b)

    login_a = await _login(client, email_a)  # token tanpa tenant
    response = await client.get(f"{API}/tenants", headers=_auth(login_a))
    assert response.status_code == 200, response.text
    assert response.json() == [
        {"tenant_id": str(t1), "name": "Alfa"},
        {"tenant_id": str(t2), "name": "Beta"},
    ]
    login_b = await _login(client, email_b)
    response = await client.get(f"{API}/tenants", headers=_auth(login_b))
    assert response.json() == [
        {"tenant_id": str(t1), "name": "Alfa"},
        {"tenant_id": str(t_only_b), "name": "Hanya B"},
    ]
    # Token ber-tid pun hanya melihat tenant miliknya, dan hasilnya tidak bergantung tenant aktif.
    login_tid = await _login(client, email_a, tenant_id=str(t1))
    again = await client.get(f"{API}/tenants", headers=_auth(login_tid))
    assert [t["tenant_id"] for t in again.json()] == [str(t1), str(t2)]
    # User tanpa keanggotaan: daftar kosong.
    _, email_c = await new_user(admin_engine)
    empty = await client.get(f"{API}/tenants", headers=_auth(await _login(client, email_c)))
    assert empty.status_code == 200 and empty.json() == []


# ----------------------------------------------------------------------------- policy RLS (§4)


async def _count(session: AsyncSession, user_id: UUID | None = None) -> list[UUID]:
    if user_id is not None:
        await session.execute(
            text("SELECT set_config('app.self_user_id', :u, true)"), {"u": str(user_id)}
        )
    rows = await session.execute(text("SELECT user_id FROM iam_memberships"))
    return [r[0] for r in rows]


async def test_self_policy_opens_nothing_without_guc_and_only_own_rows_with_it(
    factory: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    user_a, _ = await new_user(admin_engine)
    user_b, _ = await new_user(admin_engine)
    await _join(admin_engine, world.tenant_id, user_a)
    await _join(admin_engine, world.tenant_id, user_b)

    async with factory() as session:  # tanpa konteks tenant & tanpa GUC → 0 baris
        assert await _count(session) == []
    async with factory() as session:  # GUC kosong ('') juga tidak membuka apa pun
        await session.execute(text("SELECT set_config('app.self_user_id', '', true)"))
        assert await _count(session) == []
    async with factory() as session:  # GUC lain tidak berpengaruh
        await session.execute(
            text("SELECT set_config('app.user_id', :u, true)"), {"u": str(user_a)}
        )
        assert await _count(session) == []
    async with factory() as session:
        assert await _count(session, user_a) == [user_a]
        # Hanya SELECT: policy tidak memberi hak tulis lintas tenant.
        updated = await session.execute(text("UPDATE iam_memberships SET status = 'inactive'"))
        assert updated.rowcount == 0  # type: ignore[attr-defined]
        await session.rollback()
    async with factory() as session:  # GUC bersifat transaction-local: hilang setelah commit
        assert await _count(session, user_b) == [user_b]
        await session.commit()
        assert await _count(session) == []


async def test_list_user_tenants_ends_its_transaction_and_clears_guc(
    factory: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, _ = await new_user(admin_engine)
    await _join(admin_engine, world.tenant_id, user_id)
    async with factory() as session:
        tenants = await list_user_tenants(session, Principal(user_id, uuid7()))
        assert [t.tenant_id for t in tenants] == [world.tenant_id]
        left = await session.scalar(text("SELECT current_setting('app.self_user_id', true)"))
        assert not left  # None atau '' — tidak bocor ke transaksi berikutnya
        assert await _count(session) == []


async def test_tenant_isolation_policy_still_applies_to_membership_reads(
    factory: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    """`tenant_isolation` tetap berlaku bersama policy baru (tanpa bypass)."""
    user_id, _ = await new_user(admin_engine)
    other = await _new_tenant(admin_engine, "Lain")
    await _join(admin_engine, other, user_id)
    async with factory() as session:
        await session.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(world.tenant_id)}
        )
        # Konteks tenant A tanpa GUC diri: baris tenant lain tidak terlihat.
        assert user_id not in await _count(session)


async def test_mfa_activation_drops_tid_when_membership_was_lost(
    app: Any, client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    _, email, member_id, _ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    login = await _login(client, email, tenant_id=str(world.tenant_id))
    setup = await client.post(
        f"{API}/mfa/totp/setup", headers=_auth(login), json={"password": PASSWORD}
    )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE iam_memberships SET status = 'inactive' WHERE id = :m"), {"m": member_id}
        )
    activate = await client.post(
        f"{API}/mfa/totp/activate",
        headers=_auth(login),
        json={"password": PASSWORD, "code": _code(setup.json()["secret"])},
    )
    assert activate.status_code == 200, activate.text
    assert _tid(app, activate.json()["access_token"]) is None
    assert await _active_tenant(admin_engine, email) == [None]
    assert await _events(admin_engine, email, "tenant.cleared") == [
        {"tenant_id": str(world.tenant_id), "reason": "membership_lost"}
    ]


async def test_denied_tenant_login_does_not_touch_last_login_at(
    client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    _, email = await new_user(admin_engine)
    denied = await _login(client, email, tenant_id=str(world.tenant_id))
    _assert_denied(denied)
    async with admin_engine.connect() as conn:
        last = await conn.scalar(
            text("SELECT last_login_at FROM users WHERE email = :e"), {"e": email}
        )
    assert last is None


async def test_switch_audit_uses_locked_session_row_for_previous_tenant(
    client: httpx.AsyncClient, world: World, admin_engine: AsyncEngine
) -> None:
    user_id, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    second = await _new_tenant(admin_engine, "Kedua")
    await _join(admin_engine, second, user_id)
    stale = await _login(client, email)  # token tanpa tid
    first = await client.post(
        f"{API}/switch-tenant", headers=_auth(stale), json={"tenant_id": str(world.tenant_id)}
    )
    assert first.status_code == 200
    await client.post(  # token lama (tanpa tid) dipakai lagi: asal diambil dari sesi
        f"{API}/switch-tenant", headers=_auth(stale), json={"tenant_id": str(second)}
    )
    events = await _events(admin_engine, email, "tenant.switched")
    assert events[-1]["from_tenant_id"] == str(world.tenant_id)


async def test_tenant_entry_fails_closed_when_audit_cannot_be_recorded(
    client: httpx.AsyncClient,
    world: World,
    admin_engine: AsyncEngine,
    monkeypatch: Any,
) -> None:
    """Masuk tenant tanpa jejak audit tidak boleh terjadi (#9 B): seluruh transaksi batal."""
    from app.modules.auth import services as auth_services

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("audit down")

    _, email, *_ = await add_member(admin_engine, world.tenant_id, permissions=[EXPORT])
    plain = await _login(client, email)  # tanpa tenant: tak menyentuh audit
    assert plain.status_code == 200

    monkeypatch.setattr(auth_services, "record_auth_event", boom)
    with pytest.raises(RuntimeError, match="audit down"):
        await _login(client, email, tenant_id=str(world.tenant_id))
    with pytest.raises(RuntimeError, match="audit down"):
        await client.post(
            f"{API}/switch-tenant", headers=_auth(plain), json={"tenant_id": str(world.tenant_id)}
        )
    # Tidak ada sesi baru, tenant aktif sesi lama tetap kosong, tak ada jejak keberhasilan.
    assert await _active_tenant(admin_engine, email) == [None]
    assert await _events(admin_engine, email, "tenant.switched") == []
    assert len(await _events(admin_engine, email, "login.succeeded")) == 1
