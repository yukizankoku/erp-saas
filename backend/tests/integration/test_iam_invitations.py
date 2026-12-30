# ruff: noqa: F811
"""Undangan anggota (#65): kirim, tautan, cabut, dan terima, pada PostgreSQL nyata + RLS."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import get_settings
from app.core.email_outbox import render_template
from app.modules.auth.services import AuthService
from app.modules.iam import invitations
from app.modules.iam.provisioning import OwnerEmailUnverified, provision_tenant
from app.modules.iam.services import ScopeSpec
from tests.integration.iam_helpers import (
    PASSWORD,
    World,
    add_member,
    build_world,
    new_user,
    tenant_headers,
)
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import (  # noqa: F401
    _events,
    _owner_role_id,
    app,
    client,
    factory,
    iam_tables,
    world,
)
from tests.integration.test_iam_role_api import owner  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401
from tests.integration.test_plan_quota import set_plan

API = "/api/v1/iam/invitations"
MEMBERS = "/api/v1/iam/members"
VIEW, CREATE, EDIT = "iam.member.view", "iam.member.create", "iam.member.edit"
ORG = "org.company.view"
Headers = dict[str, str]
JSON = {"Content-Type": "application/json"}  # httpx tidak bisa meng-encode surrogate sendiri


def _email() -> str:
    return f"baru-{uuid4().hex}@example.com"


async def _invite(
    client: httpx.AsyncClient, headers: Headers, email: str | None = None, **body: Any
) -> httpx.Response:
    payload = {
        "email": email or _email(),
        "role_ids": [],
        "scope_all": "scopes" not in body,
        "scopes": [],
        "send_email": False,
    } | body
    return await client.post(API, json=payload, headers=headers)


async def _link(client: httpx.AsyncClient, headers: Headers, invitation_id: str) -> str:
    response = await client.post(f"{API}/{invitation_id}/link", headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    base, _, token = response.json()["url"].partition("/accept-invite#token=")
    assert base == get_settings().web_base_url
    return str(token)


async def _new_link(
    client: httpx.AsyncClient, headers: Headers, **body: Any
) -> tuple[dict[str, Any], str]:
    created = await _invite(client, headers, **body)
    assert created.status_code == 201, created.text
    return created.json(), await _link(client, headers, created.json()["id"])


async def _register(client: httpx.AsyncClient, token: str, **body: Any) -> httpx.Response:
    payload = {"token": token, "full_name": "Sari Baru", "password": PASSWORD} | body
    return await client.post(f"{API}/register", json=payload)


async def _scalar(admin: AsyncEngine, sql: str, **params: Any) -> Any:
    async with admin.connect() as conn:
        return (await conn.execute(text(sql), params)).scalar()


async def _outbox(admin: AsyncEngine, email: str) -> list[dict[str, Any]]:
    async with admin.connect() as conn:
        sql = "SELECT template, params FROM email_outbox WHERE recipient = :e ORDER BY id"
        return [dict(r._mapping) for r in await conn.execute(text(sql), {"e": email})]


async def _actor(
    app: Any, client: httpx.AsyncClient, admin: AsyncEngine, world: World, **member: Any
) -> Headers:
    member.setdefault("permissions", [VIEW, CREATE, ORG])
    if "scopes" not in member:
        member.setdefault("scope_all", True)
    user_id, email, _, _ = await add_member(admin, world.tenant_id, **member)
    return await tenant_headers(app, client, user_id, email, world.tenant_id)


async def test_new_person_joins_with_a_copied_link(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    role_id = (await add_member(admin_engine, world.tenant_id, permissions=[ORG]))[3]
    email = _email()
    invitation, token = await _new_link(
        client,
        owner,
        email=f"  {email.upper()} ",
        role_ids=[str(role_id)],
        scopes=[{"company_id": str(world.company_x)}],
    )
    assert invitation["email"] == email and invitation["expires_at"] is None
    assert [r["id"] for r in invitation["roles"]] == [str(role_id)]
    assert await _outbox(admin_engine, email) == []
    listed = (await client.get(API, headers=owner)).json()["items"]
    assert [i["id"] for i in listed] == [invitation["id"]]
    ends = datetime.fromisoformat(listed[0]["expires_at"]) - datetime.now(UTC)
    assert timedelta(days=2, hours=23) < ends <= timedelta(days=3)
    # undangan bukan member: tidak ada di daftar member sampai diterima
    members = (await client.get(MEMBERS, params={"q": email}, headers=owner)).json()
    assert members["items"] == []

    offer = await client.post(f"{API}/lookup", json={"token": token})
    assert offer.status_code == 200, offer.text
    assert offer.json()["email"] == email and offer.json()["has_account"] is None
    assert offer.json()["tenant_name"] == "T"
    async with admin_engine.begin() as conn:  # nama diisi pelanggan: tanpa bidi/kontrol
        sql = "UPDATE tenants SET name = :n WHERE id = :t"
        await conn.execute(text(sql), {"n": "T\u202e\nX", "t": world.tenant_id})
    offer = await client.post(f"{API}/lookup", json={"token": token})
    assert offer.json()["tenant_name"] == "T X"
    for bad, status in (("terlalu", 422), ("x" * 129, 422)):
        assert (await _register(client, token, password=bad)).status_code == status
    assert (await _register(client, token, full_name="  ")).status_code == 422
    # surrogate tak berpasangan (JSON ter-escape) ditolak, bukan galat 500
    for field, value in (("password", "\ud800" * 12), ("full_name", "a\ud800")):
        body = {"token": token, "full_name": "Sari", "password": PASSWORD} | {field: value}
        response = await client.post(f"{API}/register", content=json.dumps(body), headers=JSON)
        assert response.status_code == 422, field
    done = await _register(client, token)
    assert done.status_code == 201, done.text
    assert done.json() == {"tenant_id": str(world.tenant_id)}
    assert "set-cookie" not in done.headers  # tidak memberi sesi

    members = (await client.get(MEMBERS, params={"q": email}, headers=owner)).json()["items"]
    assert [(m["full_name"], m["status"]) for m in members] == [("Sari Baru", "active")]
    assert [r["id"] for r in members[0]["roles"]] == [str(role_id)]
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert login.status_code == 200
    # sekali pakai
    for again in (
        await client.post(f"{API}/lookup", json={"token": token}),
        await _register(client, token),
    ):
        assert (again.status_code, again.json()["code"]) == (400, "iam.invitation_invalid")
    assert (await client.get(API, headers=owner)).json()["items"] == []
    events = await _events(admin_engine, world.tenant_id, "iam.invitation.accepted")
    assert events[-1]["via"] == "link" and events[-1]["email"] == f"b***@{email.split('@')[1]}"
    # token (dan hash-nya) tidak pernah masuk log
    sql = "SELECT string_agg(a::text, '') FROM audit_log a WHERE tenant_id = :t"
    log = await _scalar(admin_engine, sql, t=world.tenant_id)
    assert token not in log and token.split(".")[1] not in log


async def test_the_offer_names_who_issued_the_token(
    app: Any, client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    """Pengundang = pembuat tautannya, bukan pembuat undangannya; namanya tidak bisa jadi tautan."""

    async def inviter(token: str, name: str) -> Any:
        async with admin_engine.begin() as conn:
            sql = (
                "UPDATE users SET full_name = :n WHERE id = "
                "(SELECT link_issued_by FROM iam_invitations WHERE id = :i)"
            )
            await conn.execute(text(sql), {"n": name, "i": invitation["id"]})
        offer = await client.post(f"{API}/lookup", json={"token": token})
        assert offer.status_code == 200, offer.text
        return offer.json()["invited_by_name"]

    invitation, token = await _new_link(client, owner)
    assert await inviter(token, "Rina Pemilik") == "Rina Pemilik"
    other = await _actor(app, client, admin_engine, world)
    token = await _link(client, other, invitation["id"])
    assert await inviter(token, "Budi https://evil.example/x") == "Budi https evil. example/x"


async def test_email_and_link_tokens_are_separate(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    email = _email()
    created = await _invite(client, owner | {"Accept-Language": "en"}, email, send_email=True)
    assert created.status_code == 201
    link = await _link(client, owner, created.json()["id"])
    (mail,) = await _outbox(admin_engine, email)
    assert mail["template"] == "iam.invitation"
    message = render_template(get_settings(), mail["template"], email, mail["params"])
    first = mail["params"]["token"]
    assert f"/accept-invite#token={first}" in message.text and "\nTenant: T\n" in message.text
    assert f"\nInvited by: {mail['params']['inviter']}\n" in message.text
    assert first != link
    for token in (first, link):
        assert (await client.post(f"{API}/lookup", json={"token": token})).status_code == 200
    # kirim ulang mematikan email lama; tautan baru mematikan tautan lama
    assert (
        await client.post(f"{API}/{created.json()['id']}/resend", headers=owner)
    ).status_code == 200
    second_link = await _link(client, owner, created.json()["id"])
    second = (await _outbox(admin_engine, email))[1]["params"]["token"]
    for token, status in ((first, 400), (link, 400), (second, 200), (second_link, 200)):
        response = await client.post(f"{API}/lookup", json={"token": token})
        assert response.status_code == status
    # memakai salah satu menghabiskan keduanya
    assert (await _register(client, second)).status_code == 201
    assert (await client.post(f"{API}/lookup", json={"token": second_link})).status_code == 400
    events = await _events(admin_engine, world.tenant_id, "iam.invitation.accepted")
    assert events[-1]["via"] == "email"


async def test_expired_revoked_and_malformed_tokens(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    invitation, token = await _new_link(client, owner)
    async with admin_engine.begin() as conn:
        sql = "UPDATE iam_invitations SET link_expires_at = now() - interval '1 s' WHERE id = :i"
        await conn.execute(text(sql), {"i": invitation["id"]})
    assert (await _register(client, token)).json()["code"] == "iam.invitation_invalid"
    # yang kedaluwarsa masih tampil dan bisa diberi tautan baru, lalu dicabut
    assert len((await client.get(API, headers=owner)).json()["items"]) == 1
    token = await _link(client, owner, invitation["id"])
    assert (await client.delete(f"{API}/{invitation['id']}", headers=owner)).status_code == 204
    assert (await _register(client, token)).status_code == 400
    assert (await client.get(API, headers=owner)).json()["items"] == []
    for path in ("resend", "link"):
        gone = await client.post(f"{API}/{invitation['id']}/{path}", headers=owner)
        assert gone.status_code == 404
    assert (await client.delete(f"{API}/{invitation['id']}", headers=owner)).status_code == 404
    # email yang sama bisa diundang lagi setelah dicabut
    assert (await _invite(client, owner, invitation["email"])).status_code == 201
    for bad in (
        "",
        ".",
        "abc",
        f"{uuid4().hex}.x",
        "x" * 129,
        f"{world.tenant_id.hex}.",
        "é.é",
        f"{world.tenant_id.hex}.\ud800",
    ):
        response = await client.post(
            f"{API}/lookup", content=json.dumps({"token": bad}), headers=JSON
        )
        assert (response.status_code, response.json()["code"]) == (400, "iam.invitation_invalid")


async def test_existing_account_must_sign_in_and_keeps_its_password(
    app: Any, client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    user_id, email = await new_user(admin_engine)
    before = await _scalar(admin_engine, "SELECT password_hash FROM users WHERE id = :u", u=user_id)
    _, token = await _new_link(client, owner, email=email)
    # tautan salinan tidak menyebut apakah emailnya punya akun; token dari email menyebutnya (#384)
    offer = await client.post(f"{API}/lookup", json={"token": token})
    assert offer.json()["has_account"] is None
    for known, expected in ((email, True), (_email(), False)):
        if known != email:
            assert (await _invite(client, owner, known, send_email=True)).status_code == 201
        else:
            invited = (await client.get(API, headers=owner)).json()["items"][0]["id"]
            await client.post(f"{API}/{invited}/resend", headers=owner)
        mailed = (await _outbox(admin_engine, known))[-1]["params"]["token"]
        offer = await client.post(f"{API}/lookup", json={"token": mailed})
        assert offer.json()["has_account"] is expected
    taken = await _register(client, token, password="kata sandi milik orang lain")
    assert (taken.status_code, taken.json()["code"]) == (409, "iam.invitation_account_exists")
    after = await _scalar(admin_engine, "SELECT password_hash FROM users WHERE id = :u", u=user_id)
    assert after == before

    async def signed_in(who: str) -> Headers:
        body = {"email": who, "password": PASSWORD}
        token = (await client.post("/api/v1/auth/login", json=body)).json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    body = {"token": token}
    assert (await client.post(f"{API}/accept", json=body)).status_code == 401
    other = await signed_in((await new_user(admin_engine))[1])
    wrong = await client.post(f"{API}/accept", json=body, headers=other)
    assert (wrong.status_code, wrong.json()["code"]) == (403, "iam.invitation_other_account")
    mine = await signed_in(email)
    ok = await client.post(f"{API}/accept", json=body, headers=mine)
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"tenant_id": str(world.tenant_id)}
    tenants = (await client.get("/api/v1/auth/tenants", headers=mine)).json()
    assert [t["tenant_id"] for t in tenants] == [str(world.tenant_id)]
    assert (await client.post(f"{API}/accept", json=body, headers=mine)).status_code == 400
    # akun tanpa kata sandi (mis. Owner buatan platform) pun tidak bisa diambil lewat tautan
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE users SET password_hash = NULL WHERE id = :u"),
                           {"u": user_id})  # fmt: skip
    second = await build_world(admin_engine)
    async with admin_engine.connect() as conn:
        row = await conn.execute(text("SELECT email FROM users WHERE id = :u"),
                                 {"u": second.owner_id})  # fmt: skip
        second_email = row.scalar_one()
    headers = await tenant_headers(app, client, second.owner_id, second_email, second.tenant_id)
    _, token = await _new_link(client, headers, email=email)
    assert (await _register(client, token)).status_code == 409


async def test_failed_registration_does_not_reveal_an_account(
    client: httpx.AsyncClient,
    owner: Headers,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#384: hanya pendaftaran yang tanpa penghalang lain yang boleh berujung 409; selain itu
    admin bisa menebak email yang punya akun tanpa pernah membuat akun."""
    _, taken = await new_user(admin_engine)
    hashing = invitations.hash_new_password
    for email in (taken, _email()):
        created, token = await _new_link(client, owner, email=email)
        weak = await _register(client, token, password="x")
        assert (weak.status_code, weak.json()["code"]) == (422, "auth.password_policy")

        async def revoked_meanwhile(password: str, invitation_id: str = created["id"]) -> str:
            gone = await client.delete(f"{API}/{invitation_id}", headers=owner)
            assert gone.status_code == 204
            return await hashing(password)

        monkeypatch.setattr(invitations, "hash_new_password", revoked_meanwhile)
        late = await _register(client, token)
        assert (late.status_code, late.json()["code"]) == (400, "iam.invitation_invalid")
        monkeypatch.setattr(invitations, "hash_new_password", hashing)


async def test_duplicates_and_invalid_bodies(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    _, member_email, _, _ = await add_member(admin_engine, world.tenant_id, status="inactive")
    pending = _email()
    assert (await _invite(client, owner, pending)).status_code == 201
    for taken in (member_email, pending, pending.upper()):
        response = await _invite(client, owner, taken)
        assert (response.status_code, response.json()["code"]) == (409, "iam.already_member")
    for bad in (
        "x",
        "a@b",
        "a b@c.com",
        "a@b.com,c@d.com",
        "Nama <a@b.com>",
        "ā@b.com",
        "a@b.com\r\nBcc: c@d.com",
        "a" * 250 + "@b.com",
    ):
        response = await _invite(client, owner, bad)
        assert response.status_code == 422, bad
    unknown = str(uuid4())
    for body in ({"role_ids": [unknown]}, {"scopes": [{"company_id": unknown}]}):
        assert (await _invite(client, owner, **body)).status_code == 422
    body = {"scope_all": True, "scopes": [{"company_id": str(world.company_x)}]}
    assert (await _invite(client, owner, **body)).status_code == 422
    # gagal = tidak ada sisa membership yang memegang kursi
    sql = "SELECT count(*) FROM iam_memberships WHERE tenant_id = :t AND status = 'invited'"
    assert await _scalar(admin_engine, sql, t=world.tenant_id) == 1


async def test_inviter_cannot_exceed_own_access(
    app: Any, client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    tenant = world.tenant_id
    strong = str((await add_member(admin_engine, tenant, permissions=["org.company.edit"]))[3])
    weak = str((await add_member(admin_engine, tenant, permissions=[ORG]))[3])
    owner_role = str(await _owner_role_id(admin_engine, tenant))
    admin = await _actor(app, client, admin_engine, world)
    for role in (strong, owner_role):
        assert (await _invite(client, admin, role_ids=[role])).status_code == 403
    assert (await _invite(client, admin, role_ids=[weak])).status_code == 201
    limited = await _actor(app, client, admin_engine, world, scopes=[ScopeSpec(world.company_x)])
    y, x = {"company_id": str(world.company_y)}, {"company_id": str(world.company_x)}
    assert (await _invite(client, limited)).status_code == 403  # scope_all
    assert (await _invite(client, limited, scopes=[x, y])).status_code == 403
    assert (await _invite(client, limited, scopes=[x])).status_code == 201

    # tautan memberi izin yang diundang: hanya yang memegang izin itu yang boleh membuatnya
    by_owner = (await _invite(client, owner, role_ids=[owner_role])).json()["id"]
    outside = (await _invite(client, owner, scopes=[y])).json()["id"]
    for method, path in (("POST", "/link"), ("POST", "/resend"), ("DELETE", "")):
        stronger = await client.request(method, f"{API}/{by_owner}{path}", headers=admin)
        assert stronger.status_code == 403, path
        hidden = await client.request(method, f"{API}/{outside}{path}", headers=limited)
        assert hidden.status_code == 404, path
    seen = {i["id"] for i in (await client.get(API, headers=limited)).json()["items"]}
    assert outside not in seen and by_owner not in seen and len(seen) == 1
    # izin per endpoint
    viewer = await _actor(app, client, admin_engine, world, permissions=[VIEW])
    assert (await client.get(API, headers=viewer)).status_code == 200
    assert (await _invite(client, viewer)).status_code == 403
    for method, path in (("POST", "/link"), ("POST", "/resend"), ("DELETE", "")):
        response = await client.request(method, f"{API}/{outside}{path}", headers=viewer)
        assert response.status_code == 403


async def test_invited_membership_is_not_editable_as_a_member(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    """Undangan tidak bisa diaktifkan tanpa diterima, dan role-nya terhitung dipakai."""
    role_id = (await client.post(
        "/api/v1/iam/roles", json={"name": f"R{uuid4().hex[:6]}"}, headers=owner
    )).json()["id"]  # fmt: skip
    await _invite(client, owner, role_ids=[role_id])
    sql = "SELECT membership_id FROM iam_invitations WHERE tenant_id = :t"
    member_id = await _scalar(admin_engine, sql, t=world.tenant_id)
    version = {"If-Match": '"1"'}
    for method, path, body in (
        ("POST", "/reactivate", None),
        ("POST", "/suspend", None),
        ("PUT", "/roles", {"role_ids": []}),
        ("PUT", "/scopes", {"scope_all": False, "scopes": []}),
        ("GET", "", None),
    ):
        url = f"{MEMBERS}/{member_id}{path}"
        response = await client.request(method, url, json=body, headers=owner | version)
        assert response.status_code == 404, path
    used = await client.delete(f"/api/v1/iam/roles/{role_id}", headers=owner | version)
    assert (used.status_code, used.json()["code"]) == (409, "iam.role_in_use")


async def test_invitations_hold_a_seat_until_revoked(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    await set_plan(admin_engine, world.tenant_id, "business", max_users=2)
    invitation, token = await _new_link(client, owner)
    full = await _invite(client, owner)
    assert (full.status_code, full.json()["code"]) == (409, "plan.limit_exceeded")
    assert (await client.delete(f"{API}/{invitation['id']}", headers=owner)).status_code == 204
    _, token = await _new_link(client, owner)
    assert (await _register(client, token)).status_code == 201  # tidak butuh kursi kedua
    assert (await _invite(client, owner)).status_code == 409


async def test_read_only_plan_blocks_acceptance(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    _, token = await _new_link(client, owner)
    async with admin_engine.begin() as conn:
        sql = "UPDATE tenant_plans SET status = 'read_only' WHERE tenant_id = :t"
        await conn.execute(text(sql), {"t": world.tenant_id})
    blocked = await _register(client, token)
    assert (blocked.status_code, blocked.json()["code"]) == (403, "plan.read_only")
    sql = "SELECT count(*) FROM iam_invitations WHERE tenant_id = :t AND accepted_at IS NULL"
    assert await _scalar(admin_engine, sql, t=world.tenant_id) == 1
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE tenants SET status = 'suspended' WHERE id = :t"),
                           {"t": world.tenant_id})  # fmt: skip
    assert (await client.post(f"{API}/lookup", json={"token": token})).status_code == 400


async def test_token_only_opens_its_own_tenant(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    _, token = await _new_link(client, owner)
    other = await build_world(admin_engine)
    forged = f"{other.tenant_id.hex}.{token.split('.')[1]}"
    for value in (forged, token[:-1], token + "A"):
        assert (await client.post(f"{API}/lookup", json={"token": value})).status_code == 400
        assert (await _register(client, value)).status_code == 400
    assert (await client.post(f"{API}/lookup", json={"token": token})).status_code == 200


async def test_parallel_acceptance_creates_one_member(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    invitation, token = await _new_link(client, owner)
    results = await asyncio.gather(*(_register(client, token) for _ in range(4)))
    codes = sorted(r.status_code for r in results)
    assert codes.count(201) == 1 and set(codes) <= {201, 400, 409, 429}, codes
    sql = "SELECT count(*) FROM users WHERE email = :e"
    assert await _scalar(admin_engine, sql, e=invitation["email"]) == 1
    # menerima dan mencabut bersamaan: tepat satu yang menang
    invitation, token = await _new_link(client, owner)
    joined, revoked = await asyncio.gather(
        _register(client, token), client.delete(f"{API}/{invitation['id']}", headers=owner)
    )
    assert (joined.status_code, revoked.status_code) in {(201, 404), (400, 204)}


async def test_rate_limits(
    client: httpx.AsyncClient, world: World, owner: Headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(invitations, "EMAIL_PER_RECIPIENT", (2, 86400))
    email = _email()
    created = await _invite(client, owner, email, send_email=True)
    url = f"{API}/{created.json()['id']}"
    assert (await client.post(f"{url}/resend", headers=owner)).status_code == 200
    limited = await client.post(f"{url}/resend", headers=owner)
    assert (limited.status_code, limited.json()["code"]) == (429, "auth.too_many_attempts")
    assert "retry-after" in limited.headers
    monkeypatch.setattr(invitations, "TOKEN_PER_IP", (0, 900))
    for path, body in (
        ("lookup", {"token": "a.b"}),
        ("register", {"token": "a.b", "full_name": "A", "password": PASSWORD}),
    ):
        assert (await client.post(f"{API}/{path}", json=body)).status_code == 429
    monkeypatch.setattr(invitations, "MANAGE_PER_ACTOR", (0, 3600))
    assert (await _invite(client, owner)).status_code == 429


async def test_token_dies_when_its_issuer_loses_the_right_to_grant_it(
    app: Any, client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    """Orang yang disuspend tidak bisa kembali lewat tautan yang ia salin sebelumnya."""
    member = await add_member(
        admin_engine, world.tenant_id, permissions=[VIEW, CREATE, ORG], scope_all=True
    )
    user_id, email, member_id, own_role = member
    admin = await tenant_headers(app, client, user_id, email, world.tenant_id)
    role = (await add_member(admin_engine, world.tenant_id, permissions=[ORG]))[3]
    invitation, token = await _new_link(client, admin, role_ids=[str(role)])

    async def lookup(value: str) -> httpx.Response:
        return await client.post(f"{API}/lookup", json={"token": value})

    async def set_permissions(role_id: UUID, codes: list[str]) -> None:
        async with admin_engine.begin() as conn:
            sql = "UPDATE iam_roles SET permissions = :p WHERE id = :r"
            await conn.execute(text(sql), {"p": codes, "r": role_id})

    async def set_status(status: str) -> None:
        async with admin_engine.begin() as conn:
            sql = "UPDATE iam_memberships SET status = :s WHERE id = :m"
            await conn.execute(text(sql), {"s": status, "m": member_id})

    assert (await lookup(token)).status_code == 200
    for break_it, restore in (
        (lambda: set_status("inactive"), lambda: set_status("active")),
        (  # role undangan diperluas melebihi izin pembuat tautan
            lambda: set_permissions(role, [ORG, "org.company.edit"]),
            lambda: set_permissions(role, [ORG]),
        ),
        (  # pembuat tidak lagi boleh mengundang
            lambda: set_permissions(own_role, [VIEW, ORG]),
            lambda: set_permissions(own_role, [VIEW, CREATE, ORG]),
        ),
    ):
        await break_it()
        assert (await lookup(token)).status_code == 400
        denied = await _register(client, token)
        assert (denied.status_code, denied.json()["code"]) == (400, "iam.invitation_invalid")
        await restore()
        assert (await lookup(token)).status_code == 200
    await set_status("inactive")
    fresh = await _link(client, owner, invitation["id"])  # admin lain mengambil alih
    assert (await _register(client, fresh)).status_code == 201


async def test_revoking_works_on_a_read_only_plan(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    invitation, _ = await _new_link(client, owner)
    async with admin_engine.begin() as conn:
        sql = "UPDATE tenant_plans SET status = 'read_only' WHERE tenant_id = :t"
        await conn.execute(text(sql), {"t": world.tenant_id})
    url = f"{API}/{invitation['id']}"
    assert (await client.post(f"{url}/link", headers=owner)).json()["code"] == "plan.read_only"
    assert (await client.delete(url, headers=owner)).status_code == 204


async def test_email_limits_count_only_accepted_requests(
    client: httpx.AsyncClient, world: World, owner: Headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(invitations, "EMAIL_PER_RECIPIENT", (2, 86400))
    name = f"kotak-{uuid4().hex}"
    first = f"{name}+1@example.com"
    assert (await _invite(client, owner, first, send_email=True)).status_code == 201
    for _ in range(3):  # ditolak sebelum mengirim: tidak menghabiskan jatah
        assert (await _invite(client, owner, first, send_email=True)).status_code == 409
    assert (
        await _invite(client, owner, f"{name}+2@example.com", send_email=True)
    ).status_code == 201
    third = f"{name}@example.com"
    assert (await _invite(client, owner, third, send_email=True)).status_code == 429
    items = (await client.get(API, headers=owner)).json()["items"]
    assert third not in {i["email"] for i in items}  # batas = tidak ada undangan setengah jadi
    monkeypatch.setattr(invitations, "EMAIL_PER_TENANT", (2, 86400))
    assert (await _invite(client, owner, send_email=True)).status_code == 429
    assert (await _invite(client, owner)).status_code == 201  # tautan tidak terpengaruh


async def _on_trial(admin: AsyncEngine, tenant_id: UUID) -> None:
    async with admin.begin() as conn:
        sql = (
            "UPDATE tenant_plans SET plan_code = 'trial', status = 'trial', "
            "trial_ends_at = now() + interval '30 days' WHERE tenant_id = :t"
        )
        await conn.execute(text(sql), {"t": tenant_id})


async def test_all_trial_tenants_share_one_email_limit(
    app: Any,
    client: httpx.AsyncClient,
    world: World,
    owner: Headers,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Satu orang bisa membuat beberapa tenant Trial (#389). Undangan lewat tautan tetap bisa, dan
    paket berbayar tidak ikut terhalang."""
    other = await build_world(admin_engine)
    email = await _scalar(admin_engine, "SELECT email FROM users WHERE id = :u", u=other.owner_id)
    theirs = await tenant_headers(app, client, other.owner_id, email, other.tenant_id)
    for tenant_id in (world.tenant_id, other.tenant_id):
        await _on_trial(admin_engine, tenant_id)
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM auth_throttles"))
    settings = get_settings().model_copy(update={"trial_invite_emails_per_day": 3})
    app.dependency_overrides[get_settings] = lambda: settings

    async def blocked(headers: Headers, invitation_id: str | None = None) -> bool:
        if invitation_id is None:
            response = await _invite(client, headers, send_email=True)
        else:
            response = await client.post(f"{API}/{invitation_id}/resend", headers=headers)
        if response.status_code in (200, 201):
            return False
        code = response.json()["code"]
        assert (response.status_code, code) == (429, "iam.invitation_email_limit")
        assert int(response.headers["Retry-After"]) > 0
        return True

    first = await _invite(client, owner, send_email=True)
    assert first.status_code == 201, first.text
    assert not await blocked(owner, first.json()["id"])  # kirim ulang ikut dihitung
    assert not await blocked(theirs)
    assert await blocked(theirs) and await blocked(owner)
    assert await blocked(owner, first.json()["id"])
    # jatah terakhir diambil tenant lain di antara pemeriksaan dan pencatatan
    with monkeypatch.context() as patched:
        patched.setattr(AuthService, "check_rate", AsyncMock())
        assert await blocked(theirs)
    assert (await _invite(client, theirs)).status_code == 201  # tanpa email
    await set_plan(admin_engine, world.tenant_id, "business")
    assert not await blocked(owner)


async def test_a_trial_tenant_has_a_small_daily_limit(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    """Siapa saja bisa membuat tenant Trial, jadi undangan lewat tautan pun ikut dihitung (#384)."""
    assert invitations.INVITES_PER_TRIAL == (20, 86400)
    await _on_trial(admin_engine, world.tenant_id)
    first = await _invite(client, owner, send_email=True)
    assert first.status_code == 201, first.text
    url = f"{API}/{first.json()['id']}"
    for _ in range(4):
        assert (await client.post(f"{url}/resend", headers=owner)).status_code == 200
    for _ in range(15):  # cabut lalu undang orang lain: kursinya kembali, jatahnya tidak
        created = await _invite(client, owner)
        assert created.status_code == 201, created.text
        gone = await client.delete(f"{API}/{created.json()['id']}", headers=owner)
        assert gone.status_code == 204
    for blocked in (await _invite(client, owner), await _invite(client, owner, send_email=True)):
        assert (blocked.status_code, blocked.json()["code"]) == (429, "auth.too_many_attempts")
    # tautan untuk undangan yang sudah ada tetap bisa dibuat, dan paket berbayar tidak dibatasi
    await _link(client, owner, first.json()["id"])
    await set_plan(admin_engine, world.tenant_id, "business")
    assert (await _invite(client, owner)).status_code == 201


async def test_audit_log_masks_the_invited_email(
    client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    invitation, _ = await _new_link(client, owner)
    sql = "SELECT string_agg(a::text, '') FROM audit_log a WHERE tenant_id = :t"
    log = await _scalar(admin_engine, sql, t=world.tenant_id)
    assert invitation["id"] in log and invitation["email"] not in log


async def test_lookup_does_not_wait_forever_for_an_admin_change(
    client: httpx.AsyncClient,
    world: World,
    owner: Headers,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(invitations, "AUTHZ_LOCK_TIMEOUT", "200ms")
    _, token = await _new_link(client, owner)
    async with admin_engine.begin() as conn:
        sql = "SELECT id FROM iam_memberships WHERE tenant_id = :t FOR UPDATE"
        await conn.execute(text(sql), {"t": world.tenant_id})
        blocked = await client.post(f"{API}/lookup", json={"token": token})
        assert blocked.status_code == 409
    assert (await client.post(f"{API}/lookup", json={"token": token})).status_code == 200


async def test_only_registering_with_the_emailed_token_proves_the_address(
    app: Any, client: httpx.AsyncClient, world: World, owner: Headers, admin_engine: AsyncEngine
) -> None:
    """#289: tautan salinan bisa dipakai siapa pun, jadi email akunnya belum terbukti."""
    proven = "SELECT email_verified_at IS NOT NULL FROM users WHERE email = :e"
    by_link, link = await _new_link(client, owner)
    assert (await _register(client, link)).status_code == 201
    assert await _scalar(admin_engine, proven, e=by_link["email"]) is False

    by_email = _email()
    assert (await _invite(client, owner, by_email, send_email=True)).status_code == 201
    token = (await _outbox(admin_engine, by_email))[0]["params"]["token"]
    assert (await _register(client, token)).status_code == 201
    assert await _scalar(admin_engine, proven, e=by_email) is True

    # Akun yang belum terbukti tidak bisa menjadi Owner tenant baru …
    user_id = await _scalar(
        admin_engine, "SELECT id FROM users WHERE email = :e", e=by_link["email"]
    )
    async with AsyncSession(admin_engine) as session:
        with pytest.raises(OwnerEmailUnverified):
            await provision_tenant(session, name="X", slug=_email(), owner_user_id=user_id)
    # … dan bergabung lewat undangan email pun tidak cukup: pembuat akunnya bisa masih tahu kata
    # sandinya, lalu memasang MFA yang tidak lagi lepas saat reset.
    other = await build_world(admin_engine)
    sql = "SELECT email FROM users WHERE id = :u"
    other_owner = await _scalar(admin_engine, sql, u=other.owner_id)
    headers = await tenant_headers(app, client, other.owner_id, other_owner, other.tenant_id)
    sent = await _invite(client, headers, by_link["email"], send_email=True)
    assert sent.status_code == 201
    token = (await _outbox(admin_engine, by_link["email"]))[0]["params"]["token"]
    body = {"email": by_link["email"], "password": PASSWORD}
    access = (await client.post("/api/v1/auth/login", json=body)).json()["access_token"]
    joined = await client.post(
        f"{API}/accept", json={"token": token}, headers={"Authorization": f"Bearer {access}"}
    )
    assert joined.status_code == 200, joined.text
    assert await _scalar(admin_engine, proven, e=by_link["email"]) is False
