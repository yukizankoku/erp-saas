# ruff: noqa: F811
"""Pendaftaran mandiri (#26, ADR 0022) sebagai role runtime pada PostgreSQL nyata + RLS."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.adapters.mailer import MemoryMailer
from app.core.config import get_settings
from app.core.email_outbox import OutboxDispatcher, enqueue_email, render_template
from app.modules.auth.services import prune_expired_signups
from app.modules.iam.emails import INVITATION
from app.modules.iam.signup import tenant_slug
from app.modules.notifications.jobs import EMAIL_TEMPLATE
from tests.integration.iam_helpers import PASSWORD, add_member, build_world, new_user
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import (  # noqa: F401
    Factory,
    app,
    client,
    factory,
    iam_tables,
)
from tests.integration.test_org import org_tables  # noqa: F401

API = "/api/v1/iam/signup"
COMPANY = "PT Maju Jaya, Tbk."


@pytest.fixture
async def opened(app: Any, client: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    settings = get_settings().model_copy(update={"signup_enabled": True})
    app.dependency_overrides[get_settings] = lambda: settings
    yield client
    app.dependency_overrides.pop(get_settings, None)


def _email() -> str:
    return f"daftar-{uuid4().hex}@example.com"


async def _rows(admin: AsyncEngine, sql: str, **params: Any) -> list[dict[str, Any]]:
    async with admin.connect() as conn:
        return [dict(r._mapping) for r in await conn.execute(text(sql), params)]


async def _outbox(admin: AsyncEngine, email: str) -> list[dict[str, Any]]:
    sql = "SELECT template, params FROM email_outbox WHERE recipient = :e ORDER BY id"
    return await _rows(admin, sql, e=email)


async def _token(client: httpx.AsyncClient, admin: AsyncEngine, email: str) -> str:
    response = await client.post(API, json={"email": email})
    assert (response.status_code, response.content) == (202, b"")
    return str((await _outbox(admin, email.strip().lower()))[-1]["params"]["token"])


async def _complete(client: httpx.AsyncClient, token: str, **body: Any) -> httpx.Response:
    payload = {
        "token": token,
        "full_name": "Sari Pemilik",
        "password": PASSWORD,
        "company_name": COMPANY,
        "industry": "trading",
    } | body
    return await client.post(f"{API}/complete", json=payload)


async def _tenants_named(admin: AsyncEngine, name: str) -> int:
    return len(await _rows(admin, "SELECT id FROM tenants WHERE name = :n", n=name))


async def test_closed_unless_the_server_opens_it(
    app: Any, opened: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    token = await _token(opened, admin_engine, _email())
    assert (await opened.get(API)).json() == {"open": True}
    app.dependency_overrides.pop(get_settings)  # bawaan: tertutup
    assert (await opened.get(API)).json() == {"open": False}
    email = _email()
    for response in (
        await opened.post(API, json={"email": email}),
        await opened.post(f"{API}/lookup", json={"token": token}),
        await _complete(opened, token),  # tautan yang sudah terkirim pun ikut tertutup
    ):
        assert (response.status_code, response.json()["code"]) == (403, "iam.signup_closed")
    assert await _outbox(admin_engine, email) == []


async def test_signup_creates_account_tenant_roles_and_trial(
    opened: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    email = _email()
    token = await _token(opened, admin_engine, f"  {email.upper()} ")
    assert await _rows(admin_engine, "SELECT id FROM users WHERE email = :e", e=email) == []
    offer = await opened.post(f"{API}/lookup", json={"token": token})
    assert offer.json()["email"] == email and offer.headers["cache-control"] == "no-store"
    assert offer.json()["existing_account"] is False
    done = await _complete(opened, token)
    assert done.status_code == 201, done.text
    tenant_id = done.json()["tenant_id"]
    assert UUID(tenant_id).version == 7
    (tenant,) = await _rows(
        admin_engine,
        "SELECT t.name, t.slug, t.status, p.plan_code, p.trial_ends_at, u.email_verified_at, "
        "m.scope_all, m.status AS member, r.template_key, s.industry, s.used_at, s.email, "
        "(SELECT count(*) FROM iam_roles x WHERE x.tenant_id = t.id) AS roles "
        "FROM tenants t JOIN tenant_plans p ON p.tenant_id = t.id "
        "JOIN iam_memberships m ON m.tenant_id = t.id JOIN users u ON u.id = m.user_id "
        "JOIN iam_membership_roles mr ON mr.membership_id = m.id "
        "JOIN iam_roles r ON r.id = mr.role_id JOIN auth_signups s ON s.created_tenant_id = t.id "
        "WHERE t.id = :t",
        t=tenant_id,
    )
    assert tenant["name"] == COMPANY and tenant["slug"].startswith("pt-maju-jaya-tbk-")
    assert (tenant["status"], tenant["plan_code"], tenant["roles"]) == ("active", "trial", 10)
    left = tenant["trial_ends_at"] - datetime.now(UTC)
    assert timedelta(days=29, hours=23) < left <= timedelta(days=30)
    assert (tenant["member"], tenant["scope_all"], tenant["template_key"]) == (
        "active", True, "owner",
    )  # fmt: skip
    assert tenant["email_verified_at"] and tenant["used_at"] and tenant["industry"] == "trading"
    assert tenant["email"] == "d***@example.com"  # alamat utuhnya cukup di akunnya
    login = await opened.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    mine = await opened.get(
        "/api/v1/auth/tenants", headers={"Authorization": f"Bearer {login.json()['access_token']}"}
    )
    assert [t["tenant_id"] for t in mine.json()] == [tenant_id], mine.text
    again = await _complete(opened, token)
    assert (again.status_code, again.json()["code"]) == (400, "iam.signup_invalid")


async def test_existing_account_gets_the_same_answer_and_no_link(
    opened: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    _, email = await new_user(admin_engine)
    response = await opened.post(API, json={"email": email})
    assert (response.status_code, response.content) == (202, b"")
    (mail,) = await _outbox(admin_engine, email)
    assert mail == {"template": "iam.signup_existing", "params": {"lang": "id"}}
    text_ = render_template(get_settings(), mail["template"], email, mail["params"]).text
    assert "/login" in text_ and "token" not in text_
    assert await _rows(admin_engine, "SELECT id FROM auth_signups WHERE email = :e", e=email) == []


async def test_only_the_latest_unexpired_link_works(
    opened: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    email = _email()
    old = await _token(opened, admin_engine, email)
    new = await _token(opened, admin_engine, email)
    for bad in (old, "x", "é", "a" * 5000, ""):
        response = await opened.post(f"{API}/lookup", json={"token": bad})
        assert (response.status_code, response.json()["code"]) == (400, "iam.signup_invalid")
    assert (await opened.post(f"{API}/lookup", json={"token": new})).status_code == 200
    async with admin_engine.begin() as conn:
        sql = "UPDATE auth_signups SET expires_at = now() - interval '1 second' WHERE email = :e"
        await conn.execute(text(sql), {"e": email})
    assert (await _complete(opened, new)).json()["code"] == "iam.signup_invalid"


@pytest.mark.parametrize(
    ("active", "proven"), [(True, True), (False, False)], ids=["proven", "disabled"]
)
async def test_proven_or_disabled_account_is_never_taken_over(
    opened: httpx.AsyncClient, admin_engine: AsyncEngine, active: bool, proven: bool
) -> None:
    """Juga bila akunnya baru ada setelah tautannya dikirim."""
    email, company = _email(), f"PT {uuid4().hex}"
    token = await _token(opened, admin_engine, email)
    async with admin_engine.begin() as conn:
        sql = (
            "INSERT INTO users (id, email, password_hash, is_active, email_verified_at) "
            "VALUES (:i, :e, 'asli', :a, CASE WHEN :p THEN now() END)"
        )
        await conn.execute(text(sql), {"i": uuid4(), "e": email, "a": active, "p": proven})
    await opened.post(API, json={"email": email})
    assert (await _outbox(admin_engine, email))[-1]["template"] == "iam.signup_existing"
    refused = await _complete(opened, token, company_name=company)
    assert (refused.status_code, refused.json()["code"]) == (409, "iam.signup_account_exists")
    users = await _rows(admin_engine, "SELECT password_hash FROM users WHERE email = :e", e=email)
    assert users == [{"password_hash": "asli"}]
    assert await _tenants_named(admin_engine, company) == 0


async def test_signing_up_claims_an_account_someone_else_made(
    app: Any, opened: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """#384: akun yang dibuat orang lain lewat tautan undangan tidak menghalangi pemilik emailnya,
    dan pembuatnya kehilangan kata sandi, sesi, token reset, dan MFA-nya."""
    world = await build_world(admin_engine)
    user_id, email, member_id, _ = await add_member(admin_engine, world.tenant_id, permissions=[])
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET email_verified_at = NULL WHERE id = :u"), {"u": user_id}
        )
    credentials = {"email": email, "password": PASSWORD}
    theirs = await opened.post("/api/v1/auth/login", json=credentials | {"client": "mobile"})
    assert theirs.status_code == 200, theirs.text
    async with admin_engine.begin() as conn:
        sql = "INSERT INTO user_mfa (user_id, secret_enc, enabled_at) VALUES (:u, 'x', now())"
        await conn.execute(text(sql), {"u": user_id})
        photo = "INSERT INTO user_photos (user_id, data) VALUES (:u, 'x')"
        await conn.execute(text(photo), {"u": user_id})
        shown = "UPDATE users SET photo_updated_at = now() WHERE id = :u"
        await conn.execute(text(shown), {"u": user_id})
    await opened.post("/api/v1/auth/password-reset/request", json={"email": email})
    reset = (await _outbox(admin_engine, email))[-1]["params"]["token"]

    token = await _token(opened, admin_engine, email)
    offer = await opened.post(f"{API}/lookup", json={"token": token})
    assert offer.json()["existing_account"] is True
    done = await _complete(opened, token, password="kata sandi pemilik asli")
    assert done.status_code == 201, done.text
    tenant_id = done.json()["tenant_id"]

    notice = (await _outbox(admin_engine, email))[-1]
    assert notice["template"] == "auth.password_changed" and notice["params"]["mfa_removed"] is True

    old = await opened.post("/api/v1/auth/login", json=credentials)
    assert old.status_code == 401
    bearer = {"Authorization": f"Bearer {theirs.json()['access_token']}"}
    assert (await opened.get("/api/v1/auth/me", headers=bearer)).status_code == 401
    replay = {"token": reset, "new_password": "kata sandi orang lain 2"}
    refused = await opened.post("/api/v1/auth/password-reset/confirm", json=replay)
    assert refused.status_code == 400
    mine = {"email": email, "password": "kata sandi pemilik asli", "tenant_id": tenant_id}
    login = await opened.post("/api/v1/auth/login", json=mine)
    assert login.status_code == 200 and "access_token" in login.json(), login.text  # tanpa MFA
    (user,) = await _rows(
        admin_engine,
        "SELECT full_name, email_verified_at IS NOT NULL AS proven, "
        "photo_updated_at IS NOT NULL OR EXISTS (SELECT FROM user_photos WHERE user_id = u.id) "
        "AS photo, "
        "(SELECT enabled_at FROM user_mfa WHERE user_id = u.id) AS mfa, "
        "(SELECT status FROM iam_memberships WHERE id = :m) AS elsewhere "
        "FROM users u WHERE id = :u",
        u=user_id,
        m=member_id,
    )
    # keanggotaan lamanya tetap: bisa jadi itu memang tempat ia bekerja
    assert user == {
        "full_name": "Sari Pemilik", "proven": True, "photo": False, "mfa": None,
        "elsewhere": "active",
    }  # fmt: skip
    events = await _rows(
        admin_engine, "SELECT event_type FROM security_events WHERE user_id = :u", u=user_id
    )
    assert {"signup.account_claimed", "signup.completed", "mfa.disabled"} <= {
        e["event_type"] for e in events
    }
    # sekarang terbukti: pendaftaran berikutnya hanya diajak masuk
    await opened.post(API, json={"email": email})
    assert (await _outbox(admin_engine, email))[-1]["template"] == "iam.signup_existing"


async def test_one_link_makes_one_tenant_even_in_parallel(
    opened: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    token = await _token(opened, admin_engine, _email())
    company = f"PT {uuid4().hex}"
    done = await asyncio.gather(*(_complete(opened, token, company_name=company) for _ in range(3)))
    assert sorted(r.status_code for r in done)[0] == 201
    assert all(r.status_code in (400, 409, 429) for r in done if r.status_code != 201)
    assert sum(r.status_code == 201 for r in done) == 1
    assert await _tenants_named(admin_engine, company) == 1


async def test_rejected_details_create_nothing(
    opened: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    email = _email()
    token = await _token(opened, admin_engine, email)
    for bad in (
        {"password": "pendek"}, {"company_name": "  "}, {"company_name": "PT\nMaju"},
        {"company_name": "x" * 201}, {"company_name": "\u3164"},
        {"company_name": "..."}, {"industry": "lain"}, {"full_name": ""}, {"plan": "business"},
    ):  # fmt: skip
        assert (await _complete(opened, token, **bad)).status_code == 422, bad
    assert await _rows(admin_engine, "SELECT id FROM users WHERE email = :e", e=email) == []
    assert (await _complete(opened, token, industry=None)).status_code == 201


async def test_rate_limits(opened: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    email = _email()
    name, _, domain = email.partition("@")
    aliases = [f"{name}+{label}@{domain}" for label in "abcd"]
    for alias in aliases:  # per kotak surat: diam-diam, jawabannya tetap sama
        assert (await opened.post(API, json={"email": alias})).status_code == 202
    assert [len(await _outbox(admin_engine, alias)) for alias in aliases] == [1, 1, 1, 0]
    await _token(opened, admin_engine, email)  # jatah alias habis; pemilik alamatnya tetap bisa
    tokens = [await _token(opened, admin_engine, _email()) for _ in range(5)]
    assert (await opened.post(API, json={"email": _email()})).status_code == 429  # per IP
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM auth_throttles"))
    tokens.append(await _token(opened, admin_engine, _email()))
    codes = [(await _complete(opened, token)).status_code for token in tokens]
    assert codes == [201] * 5 + [429]


async def test_total_limit_does_not_depend_on_the_address(
    app: Any, opened: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM auth_throttles"))
    settings = app.dependency_overrides[get_settings]().model_copy(
        update={"signup_emails_per_day": 4}
    )
    app.dependency_overrides[get_settings] = lambda: settings
    known = _email()
    for _ in range(5):  # dua terakhir dibuang diam-diam, jadi tidak menghabiskan jatah semua orang
        assert (await opened.post(API, json={"email": known})).status_code == 202
    await _token(opened, admin_engine, _email())
    codes = [(await opened.post(API, json={"email": e})).status_code for e in (known, _email())]
    assert codes == [429, 429]


async def test_sign_up_mail_never_delays_password_resets(
    opened: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM email_outbox"))
    _, account = await new_user(admin_engine)
    for _ in range(3):
        await _token(opened, admin_engine, _email())
    async with factory() as session:  # tenant Trial bisa dibuat siapa saja, jadi ini juga mengalah
        soon = datetime.now(UTC) + timedelta(hours=1)
        for template in (INVITATION, EMAIL_TEMPLATE):
            enqueue_email(
                session, template=template, recipient=_email(), params={}, expires_at=soon
            )
        await session.commit()
    reset = await opened.post("/api/v1/auth/password-reset/request", json={"email": account})
    assert reset.status_code == 202
    mailer = MemoryMailer()
    await OutboxDispatcher(factory, mailer, get_settings()).dispatch(limit=1)
    assert [m.to for m in mailer.sent] == [(account,)]


async def test_runtime_role_can_only_add_tenants(
    session_factory: Factory, factory: Factory, admin_engine: AsyncEngine
) -> None:
    before = await _rows(admin_engine, "SELECT id, name, slug, status FROM tenants ORDER BY id")
    create = text("SELECT platform_create_tenant(:n, :s)")
    for name, slug in (
        ("", "a"), (" x", "a"), ("x\ty", "a"), ("x" * 201, "a"), (None, "a"),
        ("x", ""), ("x", "-a"), ("x", "a-"), ("x", "A"), ("x", "a b"), ("x", "a" * 64), ("x", None),
    ):  # fmt: skip
        async with session_factory() as session:
            with pytest.raises(DBAPIError) as refused:
                await session.execute(create, {"n": name, "s": slug})
            assert getattr(refused.value.orig, "sqlstate", None) == "23514", (name, slug)
    for sql in (
        "INSERT INTO tenants (id, name, slug) VALUES (gen_random_uuid(), 'x', 'x')",
        "UPDATE tenants SET name = 'x'",
        "DELETE FROM tenants",
    ):
        async with session_factory() as session:
            with pytest.raises(DBAPIError) as refused:
                await session.execute(text(sql))
            assert getattr(refused.value.orig, "sqlstate", None) == "42501", sql
    slug = f"baru-{uuid4().hex}"
    async with session_factory() as session:
        fresh = await session.scalar(create, {"n": "Baru", "s": slug})
        await session.commit()
        with pytest.raises(DBAPIError) as refused:  # slug yang sama tidak menimpa
            await session.execute(create, {"n": "Lain", "s": slug})
        assert getattr(refused.value.orig, "sqlstate", None) == "23505"
    after = await _rows(admin_engine, "SELECT id, name, slug, status FROM tenants ORDER BY id")
    added = {"id": fresh, "name": "Baru", "slug": slug, "status": "active"}
    assert [r for r in after if r not in before] == [added]
    assert all(r in after for r in before)


async def test_unfinished_signups_are_forgotten(
    opened: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    stale, recent, finished = _email(), _email(), _email()
    for email in (stale, recent, finished):
        token = await _token(opened, admin_engine, email)
    done = await _complete(opened, token)
    assert done.status_code == 201
    params = {"stale": stale, "recent": recent, "t": done.json()["tenant_id"]}
    async with admin_engine.begin() as conn:
        sql = (
            "UPDATE auth_signups SET expires_at = now() - interval '25 hours' "
            "WHERE email = :stale OR created_tenant_id = :t"
        )
        await conn.execute(text(sql), {"stale": stale, "t": params["t"]})
    async with factory() as session:
        assert await prune_expired_signups(session) >= 1
        await session.commit()
    sql = (
        "SELECT email FROM auth_signups WHERE email IN (:stale, :recent) OR created_tenant_id = :t"
    )
    left = {r["email"] for r in await _rows(admin_engine, sql, **params)}
    assert left == {recent, "d***@example.com"}


def test_slug_is_valid_and_never_reveals_whether_a_name_is_taken() -> None:
    for name, start in (
        (COMPANY, "pt-maju-jaya-tbk-"),
        ("株式会社", "tenant-"),
        ("É" * 200, "e" * 40),
    ):
        slugs = {tenant_slug(name) for _ in range(5)}
        assert len(slugs) == 5 and all(s.startswith(start) and len(s) <= 63 for s in slugs)
