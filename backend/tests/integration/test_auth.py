"""Integrasi autentikasi lewat HTTP pada skema hasil migrasi (ADR 0006).

Aplikasi berjalan dengan role uji `app_rls_test` yang diberi **persis** grants migrasi 0003 (string
`app_runtime` diganti), sehingga test juga membuktikan hak minimal role aplikasi sudah cukup.
Setiap test memakai email & IP acak agar penghitung rate limit/lockout tidak saling memengaruhi.
"""

import asyncio
import json
import random
import re
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from app.core.adapters.mailer import MemoryMailer
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.email_outbox import OutboxDispatcher
from app.core.ids import uuid7
from app.core.ports.providers import get_access_token_codec, get_mailer
from app.core.security import passwords
from app.core.security.tokens import AccessTokenCodec
from app.main import create_app
from app.modules.auth import services
from app.modules.auth.controllers import CSRF_HEADER, REFRESH_COOKIE
from app.modules.auth.services import create_user
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.test_org import _provision_blocks, org_tables  # noqa: F401

Factory = async_sessionmaker[AsyncSession]
PASSWORD = "kata sandi yang panjang 1"
_REPO = Path(__file__).resolve().parents[3]
_AUTH_TABLES = (
    "users",
    "auth_sessions",
    "auth_refresh_tokens",
    "auth_password_resets",
    "auth_throttles",
    "user_photos",
    "security_events",
    "email_outbox",
    "user_mfa",
    "mfa_recovery_codes",
    "mfa_challenges",
)


def _grants_sql(pattern: str, role: str) -> str:
    path = next((_REPO / "backend" / "migrations" / "versions").glob(pattern))
    spec = spec_from_file_location(f"migration_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.GRANTS_SQL).replace("app_runtime", role)


def _auth_grants_sql(role: str) -> list[str]:
    # 0003 (auth) + 0004 (email_outbox) + 0005 (MFA) + 0025 (foto): grants persis seperti migrasi.
    return [
        _grants_sql("*_0003_auth.py", role),
        _grants_sql("*_0004_email_outbox.py", role),
        _grants_sql("*_0005_mfa_totp.py", role),
        _grants_sql("*_0025_user_photos.py", role),
    ]


@pytest.fixture(scope="session")
def auth_tables(database_url: str, org_tables: None) -> Iterator[None]:  # noqa: F811
    async def setup() -> None:
        from sqlalchemy.ext.asyncio import create_async_engine

        engine = create_async_engine(database_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                for grant in _auth_grants_sql(APP_TEST_ROLE):
                    await conn.execute(text(grant))
        finally:
            await engine.dispose()

    asyncio.run(setup())
    yield


@pytest.fixture
def factory(session_factory: Factory, auth_tables: None) -> Factory:
    return session_factory


@pytest.fixture(autouse=True)
async def _clean_outbox(factory: Factory, admin_engine: AsyncEngine) -> None:
    """Outbox global: kosongkan sisa antrean test lain agar `_flush` hanya melihat test ini."""
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE email_outbox SET status = 'dead', params = '{}'::jsonb "
                "WHERE status IN ('pending', 'sending')"
            )
        )


@pytest.fixture
def mailer() -> MemoryMailer:
    return MemoryMailer()


@pytest.fixture
def codec() -> AccessTokenCodec:
    return AccessTokenCodec("t" * 48, 900)


@pytest.fixture
def ip() -> str:
    return f"10.{random.randint(0, 255)}.{random.randint(0, 255)}.{random.randint(1, 254)}"  # noqa: S311


def _client(app: Any, ip: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(ip, 50000))
    # https: cookie `Secure` hanya dikirim balik lewat HTTPS.
    return httpx.AsyncClient(transport=transport, base_url="https://testserver")


@pytest.fixture
async def app(factory: Factory, mailer: MemoryMailer, codec: AccessTokenCodec) -> Any:
    application = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    application.dependency_overrides[get_session] = _session
    application.dependency_overrides[get_mailer] = lambda: mailer
    application.dependency_overrides[get_access_token_codec] = lambda: codec
    return application


@pytest.fixture
async def client(app: Any, ip: str) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(app, ip) as c:
        yield c


async def _new_user(
    factory: Factory, *, active: bool = True, email_verified: bool = True, email: str | None = None
) -> str:
    email = email or f"user-{uuid7().hex}@example.com"
    async with factory() as session:
        user = await create_user(
            session,
            email=email.upper(),
            password=PASSWORD,
            full_name="U",
            email_verified=email_verified,
        )
        user.is_active = active
        await session.commit()
    return email


async def _login(
    http: httpx.AsyncClient, email: str, password: str = PASSWORD, **extra: Any
) -> httpx.Response:
    return await http.post(
        "/api/v1/auth/login", json={"email": email, "password": password, **extra}
    )


async def _refresh_with_cookie(http: httpx.AsyncClient, token: str) -> httpx.Response:
    http.cookies.clear()
    return await http.post(
        "/api/v1/auth/refresh", headers={CSRF_HEADER: "1", "Cookie": f"{REFRESH_COOKIE}={token}"}
    )


def _bearer(response: httpx.Response) -> dict[str, str]:
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _events(admin: AsyncEngine, email: str) -> list[tuple[str, dict[str, Any]]]:
    async with admin.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT e.event_type, e.details FROM security_events e "
                "JOIN users u ON u.id = e.user_id WHERE u.email = :email "
                "ORDER BY e.occurred_at, e.id"
            ),
            {"email": email},
        )
        return [(r[0], r[1]) for r in rows]


# ---------------------------------------------------------------------------------------- login


async def test_login_sets_hardened_cookie_and_never_returns_secrets(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    response = await _login(client, email.upper())  # email tidak peka huruf besar
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 900
    assert body["refresh_token"] is None
    assert body["user"]["email"] == email
    assert PASSWORD not in response.text and "argon2" not in response.text
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"].lower()
    for part in ("httponly", "secure", "samesite=strict", "path=/api/v1/auth"):
        assert part in cookie
    me = await client.get("/api/v1/auth/me", headers=_bearer(response))
    assert me.status_code == 200 and me.json()["email"] == email
    assert [e for e, _ in await _events(admin_engine, email)] == ["login.succeeded"]


async def test_password_is_hashed_with_argon2id(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    async with admin_engine.connect() as conn:
        stored = await conn.scalar(
            text("SELECT password_hash FROM users WHERE email = :e"), {"e": email}
        )
    assert stored.startswith("$argon2id$") and PASSWORD not in stored


async def test_wrong_password_unknown_email_and_inactive_user_are_identical(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    inactive = await _new_user(factory, active=False)
    responses = [
        await _login(client, email, "salah sekali password"),
        await _login(client, f"nobody-{uuid7().hex}@example.com"),
        await _login(client, inactive),
    ]
    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1
    assert responses[0].json()["code"] == "auth.invalid_credentials"
    assert responses[0].headers["www-authenticate"] == "Bearer"
    events = await _events(admin_engine, email)
    assert events == [
        ("login.failed", {"email": services.mask_email(email), "consecutive_failures": 1})
    ]


async def test_five_consecutive_failures_lock_progressively_and_are_logged(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    for _ in range(4):
        assert (await _login(client, email, "password salah 123")).status_code == 401
    fifth = await _login(client, email, "password salah 123")
    assert fifth.status_code == 401
    # Terkunci: password benar pun ditolak tanpa verifikasi, dengan Retry-After.
    blocked = await _login(client, email)
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "auth.too_many_attempts"
    assert 1 <= int(blocked.headers["retry-after"]) <= 30
    kinds = [e for e, _ in await _events(admin_engine, email)]
    # login.failed & login.locked dicatat di transaksi yang sama (urutan di antara keduanya bebas).
    assert sorted(kinds) == sorted(["login.failed"] * 5 + ["login.locked", "login.blocked"])
    assert kinds[-1] == "login.blocked"

    # Jeda habis → gagal ke-6 mengunci lebih lama (60 dtk).
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE auth_throttles SET locked_until = now() - interval '1 s'"))
    assert (await _login(client, email, "password salah 123")).status_code == 401
    again = await _login(client, email)
    assert again.status_code == 429 and 30 < int(again.headers["retry-after"]) <= 60

    # Login berhasil setelah jeda → penghitung direset.
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE auth_throttles SET locked_until = now() - interval '1 s'"))
    assert (await _login(client, email)).status_code == 200
    assert (await _login(client, email, "password salah 123")).status_code == 401
    assert (await _login(client, email)).status_code == 200


async def test_unknown_email_is_locked_too(client: httpx.AsyncClient) -> None:
    email = f"ghost-{uuid7().hex}@example.com"
    for _ in range(5):
        assert (await _login(client, email)).status_code == 401
    assert (await _login(client, email)).status_code == 429


async def test_parallel_attempts_cannot_bypass_lockout(app: Any, ip: str, factory: Factory) -> None:
    """Review Security #4: 4 gagal + 12 percobaan paralel (12 IP) → hanya satu diverifikasi."""
    email = await _new_user(factory)
    subnet = ip.rsplit(".", 1)[0]
    async with _client(app, ip) as c:
        for _ in range(4):
            assert (await _login(c, email, "password salah 123")).status_code == 401
    clients = [_client(app, f"{subnet}.{i}") for i in range(201, 213)]
    try:
        responses = await asyncio.gather(*(_login(c, email, "password salah 123") for c in clients))
    finally:
        await asyncio.gather(*(c.aclose() for c in clients))
    codes = sorted(r.status_code for r in responses)
    assert codes == [401] + [429] * 11


async def test_parallel_refresh_with_same_token_rotates_once(
    client: httpx.AsyncClient, factory: Factory
) -> None:
    token = (await _login(client, await _new_user(factory), client="mobile")).json()[
        "refresh_token"
    ]
    responses = await asyncio.gather(
        *(client.post("/api/v1/auth/refresh", json={"refresh_token": token}) for _ in range(5))
    )
    assert sorted(r.status_code for r in responses) == [200] + [401] * 4


async def test_undecodable_password_does_not_reveal_whether_an_account_exists(
    client: httpx.AsyncClient, factory: Factory
) -> None:
    """Surrogate tak berpasangan (`"\\ud800"` di JSON): jawaban sama untuk email dikenal & tidak."""
    answers = []
    for email in (await _new_user(factory), f"tidak-ada-{random.getrandbits(64):x}@example.com"):
        body = json.dumps({"email": email, "password": "\ud800" * 12})
        response = await client.post(
            "/api/v1/auth/login", content=body, headers={"Content-Type": "application/json"}
        )
        answers.append((response.status_code, response.json()["code"]))
    assert answers[0] == answers[1] and answers[0][0] == 401


async def test_login_fails_fast_when_hasher_is_saturated(
    client: httpx.AsyncClient, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    email = await _new_user(factory)
    monkeypatch.setattr(passwords, "_in_flight", passwords.MAX_QUEUED_HASHES)
    busy = await _login(client, email)
    assert busy.status_code == 429 and busy.headers["retry-after"] == "1"
    monkeypatch.undo()
    assert (await _login(client, email)).status_code == 200


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE users SET is_active = false WHERE email = :e",
        "UPDATE users SET password_hash = 'diganti-saat-reset' WHERE email = :e",
    ],
)
async def test_account_change_during_verification_issues_no_session(
    client: httpx.AsyncClient,
    factory: Factory,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Review Security putaran 2: user dinonaktifkan/password direset selagi Argon2 berjalan."""
    email = await _new_user(factory)
    original = services.run_in_hasher

    async def racing(fn: Any, *args: Any) -> Any:
        result = await original(fn, *args)
        if fn is passwords.verify_password:
            async with admin_engine.begin() as conn:
                await conn.execute(text(change), {"e": email})
        return result

    monkeypatch.setattr(services, "run_in_hasher", racing)
    response = await _login(client, email)
    assert response.status_code == 401
    async with admin_engine.connect() as conn:
        sessions = await conn.scalar(
            text(
                "SELECT count(*) FROM auth_sessions s JOIN users u ON u.id = s.user_id "
                "WHERE u.email = :e"
            ),
            {"e": email},
        )
    assert sessions == 0


async def test_login_rate_limited_per_ip(
    app: Any, ip: str, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Jendela tetap: 300 detik bisa berganti di tengah test dan mengulang hitungan.
    monkeypatch.setattr(services, "LOGIN_PER_IP", (3, 10**9))
    email = await _new_user(factory)
    async with _client(app, ip) as c:
        codes = [(await _login(c, email)).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    async with _client(app, ip.rsplit(".", 1)[0] + ".255") as other:
        assert (await _login(other, email)).status_code == 200


async def test_validation_error_never_echoes_password_or_token(client: httpx.AsyncClient) -> None:
    secret, token = "rahasia-yang-tidak-boleh-muncul", "token-reset-rahasia-123"
    bodies = [
        ("/api/v1/auth/login", {"email": "x", "password": secret}),
        ("/api/v1/auth/login", {"email": "a@example.com", "pasword": secret}),  # salah ketik
        ("/api/v1/auth/password-reset/confirm", {"token": token, "newpassword": secret}),
        ("/api/v1/auth/refresh", {"refresh_token": 123, "x": secret}),
    ]
    for path, body in bodies:
        response = await client.post(path, json=body)
        assert response.status_code == 422, path
        assert response.json()["code"] == "request.invalid"
        assert secret not in response.text and token not in response.text


# ---------------------------------------------------------------------------------- token


async def test_access_token_required_and_validated(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    bad = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer abc.def.ghi"})
    assert bad.status_code == 401 and bad.json()["code"] == "auth.unauthenticated"


async def test_refresh_rotates_and_reuse_revokes_whole_family(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    login = await _login(client, email)
    first = client.cookies.get(REFRESH_COOKIE)
    assert first

    rotated = await client.post("/api/v1/auth/refresh", headers={CSRF_HEADER: "1"})
    assert rotated.status_code == 200, rotated.text
    second = client.cookies.get(REFRESH_COOKIE)
    assert second and second != first
    assert (await client.get("/api/v1/auth/me", headers=_bearer(rotated))).status_code == 200

    # Penyerang memakai token lama → seluruh keluarga dicabut.
    assert (await _refresh_with_cookie(client, first)).status_code == 401
    assert (await _refresh_with_cookie(client, second)).status_code == 401
    for response in (login, rotated):
        assert (await client.get("/api/v1/auth/me", headers=_bearer(response))).status_code == 401
    assert "token.reuse_detected" in [e for e, _ in await _events(admin_engine, email)]
    async with admin_engine.connect() as conn:
        reason = await conn.scalar(
            text(
                "SELECT s.revoked_reason FROM auth_sessions s JOIN users u ON u.id = s.user_id "
                "WHERE u.email = :e"
            ),
            {"e": email},
        )
    assert reason == "token_reuse"


async def test_cookie_refresh_requires_csrf_header(
    client: httpx.AsyncClient, factory: Factory
) -> None:
    await _login(client, await _new_user(factory))
    response = await client.post("/api/v1/auth/refresh")
    assert response.status_code == 403 and response.json()["code"] == "auth.csrf_header_missing"
    assert (
        await client.post("/api/v1/auth/refresh", headers={CSRF_HEADER: "1"})
    ).status_code == 200


async def test_refresh_without_or_with_unknown_token(client: httpx.AsyncClient) -> None:
    assert (
        await client.post("/api/v1/auth/refresh", headers={CSRF_HEADER: "1"})
    ).status_code == 401
    unknown = await client.post("/api/v1/auth/refresh", json={"refresh_token": "nope"})
    assert unknown.status_code == 401


async def test_mobile_client_gets_refresh_token_in_body(
    client: httpx.AsyncClient, factory: Factory
) -> None:
    login = await _login(client, await _new_user(factory), client="mobile")
    assert login.status_code == 200
    assert "set-cookie" not in login.headers
    token = login.json()["refresh_token"]
    rotated = await client.post("/api/v1/auth/refresh", json={"refresh_token": token})
    assert rotated.status_code == 200
    assert rotated.json()["refresh_token"] not in (None, token)
    again = await client.post("/api/v1/auth/refresh", json={"refresh_token": token})
    assert again.status_code == 401


async def test_expired_refresh_token_is_rejected(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    token = (await _login(client, email, client="mobile")).json()["refresh_token"]
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE auth_refresh_tokens SET expires_at = now() - interval '1 s' "
                "WHERE session_id IN (SELECT s.id FROM auth_sessions s JOIN users u "
                "ON u.id = s.user_id WHERE u.email = :e)"
            ),
            {"e": email},
        )
    assert (
        await client.post("/api/v1/auth/refresh", json={"refresh_token": token})
    ).status_code == 401


# ------------------------------------------------------------------------- sesi & perangkat


async def test_list_and_revoke_sessions(
    app: Any, ip: str, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    async with _client(app, ip) as laptop, _client(app, ip) as phone:
        a = await _login(laptop, email)
        b = await _login(phone, email, client="mobile")
        sessions = (await laptop.get("/api/v1/auth/sessions", headers=_bearer(a))).json()
        assert len(sessions) == 2
        assert sum(s["current"] for s in sessions) == 1
        phone_session = next(s["id"] for s in sessions if not s["current"])

        revoked = await laptop.delete(f"/api/v1/auth/sessions/{phone_session}", headers=_bearer(a))
        assert revoked.status_code == 204
        # Sesi dicabut → refresh token & access token sesi itu tidak berlaku lagi.
        refresh = await phone.post(
            "/api/v1/auth/refresh", json={"refresh_token": b.json()["refresh_token"]}
        )
        assert refresh.status_code == 401
        assert (await phone.get("/api/v1/auth/me", headers=_bearer(b))).status_code == 401
        again = await laptop.delete(f"/api/v1/auth/sessions/{phone_session}", headers=_bearer(a))
        assert again.status_code == 404
        remaining = (await laptop.get("/api/v1/auth/sessions", headers=_bearer(a))).json()
        assert [s["current"] for s in remaining] == [True]
    assert "session.revoked" in [e for e, _ in await _events(admin_engine, email)]


async def test_cannot_see_or_revoke_sessions_of_other_users(
    app: Any, ip: str, factory: Factory
) -> None:
    async with _client(app, ip) as alice, _client(app, ip) as bob:
        a = await _login(alice, await _new_user(factory))
        b = await _login(bob, await _new_user(factory))
        bob_sessions = (await bob.get("/api/v1/auth/sessions", headers=_bearer(b))).json()
        target = bob_sessions[0]["id"]
        alice_sessions = (await alice.get("/api/v1/auth/sessions", headers=_bearer(a))).json()
        assert target not in [s["id"] for s in alice_sessions]
        denied = await alice.delete(f"/api/v1/auth/sessions/{target}", headers=_bearer(a))
        assert denied.status_code == 404
        assert (await bob.get("/api/v1/auth/me", headers=_bearer(b))).status_code == 200


async def test_revoke_other_sessions_keeps_current_and_other_users(
    app: Any, ip: str, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    other_email = await _new_user(factory)
    url = "/api/v1/auth/sessions/revoke-others"
    async with (
        _client(app, ip) as laptop,
        _client(app, ip) as phone,
        _client(app, ip) as tablet,
        _client(app, ip) as stranger,
    ):
        a = await _login(laptop, email, client="mobile")
        b = await _login(phone, email, client="mobile")
        c = await _login(tablet, email, client="mobile")
        x = await _login(stranger, other_email, client="mobile")

        out = await laptop.post(url, headers=_bearer(a))
        assert out.status_code == 200, out.text
        assert out.json() == {"revoked": 2}

        for http, login in ((phone, b), (tablet, c)):
            token = {"refresh_token": login.json()["refresh_token"]}
            assert (await http.post("/api/v1/auth/refresh", json=token)).status_code == 401
            me = await http.get("/api/v1/auth/me", headers=_bearer(login))
            assert me.status_code == 401
            # Sesi yang sudah dicabut tidak bisa mencabut sesi yang tersisa.
            assert (await http.post(url, headers=_bearer(login))).status_code == 401
        for http, login in ((laptop, a), (stranger, x)):
            assert (await http.get("/api/v1/auth/me", headers=_bearer(login))).status_code == 200
            token = {"refresh_token": login.json()["refresh_token"]}
            assert (await http.post("/api/v1/auth/refresh", json=token)).status_code == 200

        again = await laptop.post(url, headers=_bearer(a))
        assert again.status_code == 200 and again.json() == {"revoked": 0}

    events = [d for e, d in await _events(admin_engine, email) if e == "session.revoked_others"]
    assert events == [{"count": 2}]  # panggilan kedua (0 sesi) tidak membuat event
    async with admin_engine.connect() as conn:
        reasons = await conn.scalars(
            text(
                "SELECT s.revoked_reason FROM auth_sessions s JOIN users u ON u.id = s.user_id "
                "WHERE u.email = :e AND s.revoked_at IS NOT NULL"
            ),
            {"e": email},
        )
        assert list(reasons) == ["revoked", "revoked"]


async def test_revoke_other_sessions_does_not_count_expired(
    app: Any, ip: str, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    async with _client(app, ip) as laptop, _client(app, ip) as phone:
        a = await _login(laptop, email)
        await _login(phone, email)
        current = (await laptop.get("/api/v1/auth/sessions", headers=_bearer(a))).json()
        keep = next(s["id"] for s in current if s["current"])
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE auth_sessions SET expires_at = now() - interval '1 s' "
                    "WHERE id <> :keep AND user_id = (SELECT id FROM users WHERE email = :e)"
                ),
                {"keep": keep, "e": email},
            )
        out = await laptop.post("/api/v1/auth/sessions/revoke-others", headers=_bearer(a))
        assert out.json() == {"revoked": 0}
    assert "session.revoked_others" not in [e for e, _ in await _events(admin_engine, email)]


async def test_concurrent_revoke_others_leaves_exactly_one_session(
    app: Any, ip: str, factory: Factory
) -> None:
    email = await _new_user(factory)
    url = "/api/v1/auth/sessions/revoke-others"
    async with _client(app, ip) as laptop, _client(app, ip) as phone:
        a = await _login(laptop, email)
        b = await _login(phone, email)
        results = await asyncio.gather(
            laptop.post(url, headers=_bearer(a)), phone.post(url, headers=_bearer(b))
        )
        assert sorted(r.status_code for r in results) == [200, 401]
        alive = [
            (await http.get("/api/v1/auth/me", headers=_bearer(login))).status_code
            for http, login in ((laptop, a), (phone, b))
        ]
        assert sorted(alive) == [200, 401]


async def test_revoke_other_sessions_waits_for_inflight_login(
    app: Any, ip: str, factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Login memegang kunci user sampai commit; sesinya harus ikut tercabut, bukan lolos."""
    email = await _new_user(factory)
    async with _client(app, ip) as laptop:
        a = await _login(laptop, email)
        async with admin_engine.begin() as login_tx:
            user_id = await login_tx.scalar(
                text("SELECT id FROM users WHERE email = :e FOR UPDATE"), {"e": email}
            )
            await login_tx.execute(
                text(
                    "INSERT INTO auth_sessions (id, user_id, expires_at) "
                    "VALUES (:id, :u, now() + interval '1 day')"
                ),
                {"id": uuid7(), "u": user_id},
            )
            revoke = asyncio.create_task(
                laptop.post("/api/v1/auth/sessions/revoke-others", headers=_bearer(a))
            )
            done, _ = await asyncio.wait({revoke}, timeout=0.5)
            assert not done  # menunggu kunci user
        assert (await revoke).json() == {"revoked": 1}


async def test_revoke_other_sessions_requires_authentication(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/auth/sessions/revoke-others")
    assert response.status_code == 401


async def test_patch_me_changes_only_own_profile(app: Any, ip: str, factory: Factory) -> None:
    async with _client(app, ip) as alice, _client(app, ip) as bob:
        a = await _login(alice, await _new_user(factory))
        b = await _login(bob, await _new_user(factory))
        out = await alice.patch(
            "/api/v1/auth/me",
            headers=_bearer(a),
            json={"full_name": "  Alice  ", "locale": "en", "timezone": "Asia/Jakarta"},
        )
        assert out.status_code == 200, out.text
        assert out.json()["full_name"] == "Alice"
        assert out.json()["locale"] == "en" and out.json()["timezone"] == "Asia/Jakarta"
        other = (await bob.get("/api/v1/auth/me", headers=_bearer(b))).json()
        assert other["full_name"] == "U" and other["locale"] is None and other["timezone"] is None
        # id di body tidak dikenali → 422 (tidak ada jalur mengubah user lain)
        bad = await alice.patch(
            "/api/v1/auth/me", headers=_bearer(a), json={"id": other["id"], "locale": "id"}
        )
        assert bad.status_code == 422


async def test_patch_me_partial_and_reset(app: Any, ip: str, factory: Factory) -> None:
    async with _client(app, ip) as http:
        login = await _login(http, await _new_user(factory))
        h = _bearer(login)
        await http.patch("/api/v1/auth/me", headers=h, json={"locale": "en", "timezone": "UTC"})
        me = (await http.patch("/api/v1/auth/me", headers=h, json={"full_name": "Baru"})).json()
        assert me["full_name"] == "Baru" and me["locale"] == "en" and me["timezone"] == "UTC"
        me = (await http.patch("/api/v1/auth/me", headers=h, json={"timezone": None})).json()
        assert me["timezone"] is None and me["locale"] == "en"
        me = (await http.patch("/api/v1/auth/me", headers=h, json={"locale": None})).json()
        assert me["locale"] is None and me["full_name"] == "Baru"
        assert (await http.patch("/api/v1/auth/me", headers=h, json={})).status_code == 200
        got = (await http.get("/api/v1/auth/me", headers=h)).json()
        assert got["full_name"] == "Baru" and got["locale"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"locale": "fr"},
        {"locale": ""},
        {"timezone": "Mars/Olympus"},
        {"timezone": ""},
        {"full_name": ""},
        {"full_name": "   "},
        {"full_name": None},
        {"full_name": "a\x00b"},
        {"full_name": "a\nb"},
        {"full_name": "evil\u202egnp.exe"},
        {"full_name": "a\u200bb"},
        {"full_name": "a\u2028b"},
        {"timezone": "localtime"},
        {"timezone": "posixrules"},
        {"timezone": "Factory"},
        {"full_name": "x" * 201},
        {"email": "x@example.com"},
        {"is_active": False},
    ],
)
async def test_patch_me_rejects_invalid(
    app: Any, ip: str, factory: Factory, payload: dict[str, Any]
) -> None:
    async with _client(app, ip) as http:
        login = await _login(http, await _new_user(factory))
        out = await http.patch("/api/v1/auth/me", headers=_bearer(login), json=payload)
        assert out.status_code == 422, out.text


async def test_patch_me_accepts_alias_and_normalizes_name(
    app: Any, ip: str, factory: Factory
) -> None:
    async with _client(app, ip) as http:
        login = await _login(http, await _new_user(factory))
        out = await http.patch(
            "/api/v1/auth/me",
            headers=_bearer(login),
            json={"timezone": "US/Pacific", "full_name": "Cafe\u0301"},
        )
        assert out.status_code == 200, out.text
        assert out.json()["timezone"] == "US/Pacific" and out.json()["full_name"] == "Caf\u00e9"


async def test_patch_me_logs_only_changed_field_names(
    app: Any, ip: str, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    async with _client(app, ip) as http:
        h = _bearer(await _login(http, email))
        await http.patch(
            "/api/v1/auth/me", headers=h, json={"locale": "en", "full_name": "Rahasia"}
        )
        await http.patch("/api/v1/auth/me", headers=h, json={"locale": "en"})  # tanpa perubahan
    events = [d for e, d in await _events(admin_engine, email) if e == "profile_updated"]
    assert events == [{"fields": ["full_name", "locale"]}]


async def test_patch_me_rejected_after_session_revoked_or_user_disabled(
    app: Any, ip: str, factory: Factory, admin_engine: AsyncEngine
) -> None:
    async with _client(app, ip) as http:
        email = await _new_user(factory)
        h = _bearer(await _login(http, email))
        assert (await http.post("/api/v1/auth/logout", headers=h)).status_code == 204
        assert (
            await http.patch("/api/v1/auth/me", headers=h, json={"locale": "en"})
        ).status_code == 401

        email2 = await _new_user(factory)
        h2 = _bearer(await _login(http, email2))
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE users SET is_active = false WHERE email = :e"), {"e": email2}
            )
        assert (
            await http.patch("/api/v1/auth/me", headers=h2, json={"locale": "en"})
        ).status_code == 401


async def test_users_locale_check_constraint_rejects_other_values(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    async with admin_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="ck_users_locale"):
            await conn.execute(
                text("UPDATE users SET locale = 'fr' WHERE email = :e"), {"e": email}
            )


async def test_patch_me_requires_auth(app: Any, ip: str, factory: Factory) -> None:
    async with _client(app, ip) as http:
        out = await http.patch("/api/v1/auth/me", json={"locale": "en"})
        assert out.status_code == 401


async def test_logout_revokes_session_and_clears_cookie(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    login = await _login(client, email)
    cookie = client.cookies.get(REFRESH_COOKIE)
    out = await client.post("/api/v1/auth/logout", headers=_bearer(login))
    assert out.status_code == 204
    assert (
        'refresh_token=""' in out.headers["set-cookie"]
        or "max-age=0" in out.headers["set-cookie"].lower()
    )
    assert (await client.get("/api/v1/auth/me", headers=_bearer(login))).status_code == 401
    refresh = await client.post("/api/v1/auth/refresh", json={"refresh_token": cookie})
    assert refresh.status_code == 401
    assert "logout" in [e for e, _ in await _events(admin_engine, email)]


# --------------------------------------------------------------------------- reset password


async def _flush(factory: Factory, mailer: MemoryMailer) -> None:
    """Jalankan outbox (seperti cron) agar email yang diantre sampai ke `mailer`."""
    await OutboxDispatcher(factory, mailer, Settings()).dispatch(limit=100)


def _token_from(mailer: MemoryMailer) -> str:
    match = re.search(r"#token=([A-Za-z0-9_\-]+)", mailer.sent[-1].text)
    assert match
    return match.group(1)


async def test_password_reset_flow(
    client: httpx.AsyncClient, factory: Factory, mailer: MemoryMailer, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    old_login = await _login(client, email)
    unknown = await client.post(
        "/api/v1/auth/password-reset/request", json={"email": f"x-{uuid7().hex}@example.com"}
    )
    known = await client.post("/api/v1/auth/password-reset/request", json={"email": email})
    assert unknown.status_code == known.status_code == 202
    assert unknown.content == known.content
    assert mailer.sent == []  # diantre di outbox, belum dikirim
    await _flush(factory, mailer)
    assert len(mailer.sent) == 1 and mailer.sent[0].to == (email,)
    token = _token_from(mailer)

    weak = await client.post(
        "/api/v1/auth/password-reset/confirm", json={"token": token, "new_password": "pendek"}
    )
    assert weak.status_code == 422 and weak.json()["code"] == "auth.password_policy"
    assert "pendek" not in weak.text

    new_password = "kata sandi baru yang panjang"
    done = await client.post(
        "/api/v1/auth/password-reset/confirm", json={"token": token, "new_password": new_password}
    )
    assert done.status_code == 204
    # Token sekali pakai; sesi lama dicabut; password lama tak berlaku.
    reuse = await client.post(
        "/api/v1/auth/password-reset/confirm", json={"token": token, "new_password": new_password}
    )
    assert reuse.status_code == 400 and reuse.json()["code"] == "auth.invalid_reset_token"
    assert (await client.get("/api/v1/auth/me", headers=_bearer(old_login))).status_code == 401
    assert (await _login(client, email)).status_code == 401
    assert (await _login(client, email, new_password)).status_code == 200
    await _flush(factory, mailer)
    assert len(mailer.sent) == 2
    notice = mailer.sent[-1]
    assert notice.to == (email,) and "#token=" not in notice.text
    async with admin_engine.connect() as conn:  # token tidak tersimpan setelah terkirim
        rows = (
            await conn.execute(
                text("SELECT status, params FROM email_outbox WHERE recipient = :e"), {"e": email}
            )
        ).all()
    assert [(r[0], r[1]) for r in rows] == [("sent", {}), ("sent", {})]
    kinds = [e for e, _ in await _events(admin_engine, email)]
    assert "password_reset.requested" in kinds and "password_reset.completed" in kinds


async def test_new_reset_request_invalidates_previous_token(
    client: httpx.AsyncClient, factory: Factory, mailer: MemoryMailer
) -> None:
    email = await _new_user(factory)
    await client.post("/api/v1/auth/password-reset/request", json={"email": email})
    await _flush(factory, mailer)
    first = _token_from(mailer)
    await client.post("/api/v1/auth/password-reset/request", json={"email": email})
    await _flush(factory, mailer)
    second = _token_from(mailer)
    body = {"token": first, "new_password": "kata sandi baru yang panjang"}
    assert (await client.post("/api/v1/auth/password-reset/confirm", json=body)).status_code == 400
    body["token"] = second
    assert (await client.post("/api/v1/auth/password-reset/confirm", json=body)).status_code == 204


async def test_reset_confirmation_locks_the_user_before_the_token(
    client: httpx.AsyncClient, factory: Factory, mailer: MemoryMailer, admin_engine: AsyncEngine
) -> None:
    """Permintaan reset mengunci user lalu token. Konfirmasi dengan urutan terbalik = deadlock."""
    email = await _new_user(factory)
    await client.post("/api/v1/auth/password-reset/request", json={"email": email})
    await _flush(factory, mailer)
    body = {"token": _token_from(mailer), "new_password": "kata sandi baru yang panjang"}
    waiting = (
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE wait_event_type = 'Lock' AND datname = current_database()"
    )
    async with admin_engine.connect() as watcher, admin_engine.begin() as conn:
        user_id = await conn.scalar(
            text("SELECT id FROM users WHERE email = :e FOR UPDATE"), {"e": email}
        )
        confirm = asyncio.create_task(client.post("/api/v1/auth/password-reset/confirm", json=body))
        for _ in range(200):
            if await watcher.scalar(text(waiting)):
                break
            await watcher.rollback()  # pg_stat_activity dibekukan per transaksi
            await asyncio.sleep(0.02)
        else:
            raise AssertionError("konfirmasi tidak menunggu kunci user")
        # Langkah kedua permintaan reset; harus langsung jalan karena token belum dikunci.
        await conn.execute(text("SET LOCAL lock_timeout = '2s'"))
        await conn.execute(
            text("UPDATE auth_password_resets SET used_at = now() WHERE user_id = :u"),
            {"u": user_id},
        )
    assert (await confirm).status_code == 400  # token sudah diganti permintaan baru


async def test_expired_reset_token_is_rejected(
    client: httpx.AsyncClient, factory: Factory, mailer: MemoryMailer, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    await client.post("/api/v1/auth/password-reset/request", json={"email": email})
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE auth_password_resets SET expires_at = now() - interval '1 s' "
                "WHERE user_id = (SELECT id FROM users WHERE email = :e)"
            ),
            {"e": email},
        )
    await _flush(factory, mailer)
    body = {"token": _token_from(mailer), "new_password": "kata sandi baru yang panjang"}
    assert (await client.post("/api/v1/auth/password-reset/confirm", json=body)).status_code == 400


async def test_reset_requests_per_email_are_capped_silently(
    client: httpx.AsyncClient, factory: Factory, mailer: MemoryMailer
) -> None:
    email = await _new_user(factory)
    for _ in range(5):
        response = await client.post("/api/v1/auth/password-reset/request", json={"email": email})
        assert response.status_code == 202
    await _flush(factory, mailer)
    assert len(mailer.sent) == services.RESET_REQUEST_PER_EMAIL[0]


async def test_reset_emails_per_mailbox_are_capped_daily(
    client: httpx.AsyncClient,
    factory: Factory,
    mailer: MemoryMailer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#393: satu kotak surat tidak bisa menghabiskan kuota email harian. Alias `+` berbagi satu
    jatah, tetapi tidak menghabiskan jatah alamat polosnya."""
    monkeypatch.setattr(services, "RESET_REQUEST_PER_EMAIL", (100, 3600))
    monkeypatch.setattr(services, "RESET_REQUEST_PER_IP", (100, 900))
    plain = await _new_user(factory)
    name, _, domain = plain.partition("@")
    aliases = [await _new_user(factory, email=f"{name}+{i}@{domain}") for i in range(2)]
    limit = services.RESET_REQUEST_PER_MAILBOX_DAILY[0]

    async def ask(*emails: str) -> int:
        for email in emails:
            r = await client.post("/api/v1/auth/password-reset/request", json={"email": email})
            assert r.status_code == 202  # jawabannya sama walau tidak dikirim
        before = len(mailer.sent)
        await _flush(factory, mailer)
        return len(mailer.sent) - before

    assert await ask(*(aliases * limit)) == limit
    assert await ask(*([plain] * (limit + 2))) == limit


async def test_reset_emails_to_unproven_addresses_share_one_daily_limit(
    app: Any,
    client: httpx.AsyncClient,
    factory: Factory,
    mailer: MemoryMailer,
    admin_engine: AsyncEngine,
) -> None:
    """#400: satu tenant bisa membuat banyak akun beralamat karangan lewat tautan undangan."""
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM auth_throttles"))
    settings = get_settings().model_copy(update={"unproven_reset_emails_per_day": 2})
    app.dependency_overrides[get_settings] = lambda: settings
    unproven = [await _new_user(factory, email_verified=False) for _ in range(3)]
    proven = [await _new_user(factory) for _ in range(3)]

    async def ask(*emails: str) -> list[str]:
        for email in emails:
            r = await client.post("/api/v1/auth/password-reset/request", json={"email": email})
            assert (r.status_code, r.content) == (202, neutral)
        mailer.sent.clear()
        await _flush(factory, mailer)
        return sorted(m.to[0] for m in mailer.sent)

    unknown = {"email": f"{uuid7().hex}@example.com"}
    neutral = (await client.post("/api/v1/auth/password-reset/request", json=unknown)).content
    assert await ask(*proven) == sorted(proven)  # tidak ikut dihitung
    assert await ask(unproven[0]) == [unproven[0]]
    token = _token_from(mailer)
    assert await ask(unproven[1], unproven[2], unproven[0]) == [unproven[1]]
    assert await ask(proven[0]) == [proven[0]]  # dan tidak terhalang
    # Permintaan yang tidak dikirim tidak mematikan tautan yang sudah sampai.
    body = {"token": token, "new_password": "sandi baru yang panjang 2026"}
    done = await client.post("/api/v1/auth/password-reset/confirm", json=body)
    assert done.status_code == 204, done.text


async def test_secrets_never_reach_logs(
    client: httpx.AsyncClient,
    factory: Factory,
    mailer: MemoryMailer,
    admin_engine: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    email = await _new_user(factory)
    await _login(client, email, "password salah sekali")
    login = await _login(client, email, client="mobile")
    refresh_token = login.json()["refresh_token"]
    await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    await client.post("/api/v1/auth/password-reset/request", json={"email": email})
    await _flush(factory, mailer)
    reset_token = _token_from(mailer)
    async with admin_engine.connect() as conn:
        stored = await conn.scalar(
            text("SELECT password_hash FROM users WHERE email = :e"), {"e": email}
        )
        details = await conn.scalar(
            text(
                "SELECT string_agg(details::text, ' ') FROM security_events WHERE user_id = "
                "(SELECT id FROM users WHERE email = :e)"
            ),
            {"e": email},
        )
    for value in (PASSWORD, "password salah sekali", stored, refresh_token, reset_token):
        assert value not in caplog.text
        assert value not in details


# ------------------------------------------------------------------------- hak role aplikasi


async def test_security_events_are_append_only_for_app_role(
    session_factory: Factory, auth_tables: None
) -> None:
    async with session_factory() as session:
        await session.execute(
            text("INSERT INTO security_events (id, event_type) VALUES (:id, 'test')"),
            {"id": uuid7()},
        )
        await session.commit()
    for statement in ("UPDATE security_events SET event_type = 'x'", "DELETE FROM security_events"):
        async with session_factory() as session:
            with pytest.raises(DBAPIError, match="permission denied"):
                await session.execute(text(statement))
    for statement in ("DELETE FROM users", "DELETE FROM auth_sessions"):
        async with session_factory() as session:
            with pytest.raises(DBAPIError, match="permission denied"):
                await session.execute(text(statement))


async def test_provisioning_script_keeps_auth_grants_minimal(
    auth_tables: None, admin_engine: AsyncEngine
) -> None:
    """Migrasi 0003 lalu skrip provisioning dijalankan ulang → hak `app_runtime` tetap minimal."""
    quote = "$" * 2
    role = "app_runtime"

    async def privileges(conn: Any, table: str) -> set[str]:
        out = set()
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            q = text(f"SELECT has_table_privilege('{role}', '{table}', '{priv}')")
            if await conn.scalar(q):
                out.add(priv)
        return out

    expected = {
        "users": {"SELECT", "INSERT", "UPDATE"},
        "auth_sessions": {"SELECT", "INSERT", "UPDATE"},
        "auth_refresh_tokens": {"SELECT", "INSERT", "UPDATE"},
        "auth_password_resets": {"SELECT", "INSERT", "UPDATE"},
        "auth_throttles": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "user_photos": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "security_events": {"SELECT", "INSERT"},
        "email_outbox": {"SELECT", "INSERT", "UPDATE"},
        "user_mfa": {"SELECT", "INSERT", "UPDATE"},
        "mfa_recovery_codes": {"SELECT", "INSERT", "UPDATE"},
        "mfa_challenges": {"SELECT", "INSERT", "UPDATE"},
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                f"DO {quote} BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = "
                f"'{role}') THEN CREATE ROLE {role} NOLOGIN; END IF; END {quote}"
            )
        )
        for grant in _auth_grants_sql(role):
            await conn.execute(text(grant))
        assert {t: await privileges(conn, t) for t in _AUTH_TABLES} == expected
        await conn.execute(
            text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}")
        )
        for block in _provision_blocks():
            await conn.execute(text(block))
        assert {t: await privileges(conn, t) for t in _AUTH_TABLES} == expected
        await conn.rollback()


# --- #88: pemangkasan auth_throttles ---------------------------------------------------------


async def _seed_throttle(
    admin: AsyncEngine, tag: str, *, age: timedelta, locked: timedelta | None = None
) -> bytes:
    bucket = services._bucket("prune-test", tag)
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO auth_throttles (bucket, count, window_start, locked_until, updated_at)"
                " VALUES (:b, 7, now() - CAST(:age AS interval),"
                " now() + CAST(:lock AS interval), now() - CAST(:age AS interval))"
            ),
            {"b": bucket, "age": age, "lock": locked},
        )
    return bucket


async def _exists(admin: AsyncEngine, bucket: bytes) -> bool:
    async with admin.connect() as conn:
        row = await conn.execute(
            text("SELECT 1 FROM auth_throttles WHERE bucket = :b"), {"b": bucket}
        )
        return row.first() is not None


async def _prune(factory: Factory, **kw: Any) -> int:
    async with factory() as session, session.begin():
        return await services.prune_auth_throttles(session, **kw)


async def test_prune_removes_only_fully_expired_rows(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM auth_throttles"))
    old = await _seed_throttle(admin_engine, "old", age=timedelta(days=3))
    old_lock = await _seed_throttle(
        admin_engine, "old-lock", age=timedelta(days=3), locked=timedelta(days=-2)
    )
    recent = await _seed_throttle(admin_engine, "recent", age=timedelta(hours=2))
    margin = await _seed_throttle(admin_engine, "margin", age=timedelta(hours=24, minutes=30))
    locked = await _seed_throttle(
        admin_engine, "locked", age=timedelta(days=3), locked=timedelta(minutes=10)
    )
    unlocked = await _seed_throttle(
        admin_engine, "unlocked", age=timedelta(days=3), locked=timedelta(minutes=-10)
    )
    assert await _prune(factory, batch_size=1000) == 2
    assert not await _exists(admin_engine, old)
    assert not await _exists(admin_engine, old_lock)
    for kept in (recent, margin, locked, unlocked):
        assert await _exists(admin_engine, kept)
    assert await _prune(factory, batch_size=1000) == 0  # idempoten


async def test_prune_is_batched(factory: Factory, admin_engine: AsyncEngine) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM auth_throttles"))
    for i in range(5):
        await _seed_throttle(admin_engine, f"b{i}", age=timedelta(days=3))
    assert [await _prune(factory, batch_size=2) for _ in range(4)] == [2, 2, 1, 0]
    with pytest.raises(ValueError):
        await _prune(factory, batch_size=0)


async def test_locked_account_stays_locked_after_prune(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    for _ in range(5):
        assert (await _login(client, email, "password salah 123")).status_code == 401
    # Aktivitas lama tetapi lockout masih berlaku: tidak boleh terpangkas.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE auth_throttles SET updated_at = now() - interval '3 days', "
                "window_start = now() - interval '3 days' WHERE locked_until > now()"
            )
        )
    await _prune(factory, batch_size=1000)
    assert (await _login(client, email)).status_code == 429  # password benar pun ditolak


async def test_dispatch_endpoint_runs_prune_job(
    client: httpx.AsyncClient,
    factory: Factory,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    secret = "p" * 40
    monkeypatch.setenv("OUTBOX_DISPATCH_SECRET", secret)
    get_settings.cache_clear()
    old = await _seed_throttle(admin_engine, "via-endpoint", age=timedelta(days=3))
    # Sesi runtime (role aplikasi uji, grants persis migrasi), bukan owner.
    monkeypatch.setattr("app.modules.auth.jobs.get_prune_sessions", lambda: factory)
    monkeypatch.setattr("app.modules.auth.jobs._last_run", None)
    url = "/api/internal/email-outbox/dispatch"
    response = await client.post(url, headers={"Authorization": f"Bearer {secret}"})
    assert response.status_code == 200
    assert not await _exists(admin_engine, old)

    # Panggilan berikutnya dalam interval tidak memangkas lagi (batasi biaya).
    again = await _seed_throttle(admin_engine, "within-interval", age=timedelta(days=3))
    await client.post(url, headers={"Authorization": f"Bearer {secret}"})
    assert await _exists(admin_engine, again)
    monkeypatch.setattr("app.modules.auth.jobs._last_run", None)
    await client.post(url, headers={"Authorization": f"Bearer {secret}"})
    assert not await _exists(admin_engine, again)
    get_settings.cache_clear()


def test_maintenance_jobs_are_registered() -> None:
    from app.core.internal_api import MAINTENANCE_JOBS
    from app.core.ports.jobs import job_handlers

    create_app()  # memuat controllers -> mendaftarkan job
    for name in MAINTENANCE_JOBS:
        job_handlers.get(name)  # KeyError bila hilang


def test_retention_covers_every_window_and_failure_memory() -> None:
    from datetime import timedelta as td

    from app.modules.auth import mfa_service

    windows = [
        getattr(m, n)[1]
        for m in (services, mfa_service)
        for n in dir(m)
        if n.endswith(("_PER_IP", "_PER_EMAIL")) and isinstance(getattr(m, n), tuple)
    ]
    assert len(windows) >= 7
    retention = services.throttle_retention()
    assert retention >= services.FAILURE_MEMORY
    assert all(retention >= td(seconds=w) for w in windows)
