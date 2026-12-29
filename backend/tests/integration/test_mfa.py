# ruff: noqa: F811
"""Integrasi MFA TOTP lewat HTTP pada skema hasil migrasi (ADR 0007).

Memakai fixture & helper test auth (role uji dengan grants persis migrasi 0003-0005).
"""

import asyncio
import logging
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.adapters.mailer import MemoryMailer
from app.core.ids import uuid7
from app.core.ports.providers import get_field_cipher
from app.core.security import totp
from app.core.security.tokens import AccessTokenCodec
from tests.integration.test_auth import (  # noqa: F401
    PASSWORD,
    Factory,
    _bearer,
    _clean_outbox,
    _client,
    _flush,
    _login,
    _new_user,
    _token_from,
    app,
    auth_tables,
    client,
    codec,
    factory,
    ip,
    mailer,
)
from tests.integration.test_org import _provision_blocks, org_tables  # noqa: F401

API = "/api/v1/auth"


def _code(secret: str, offset: int = 0) -> str:
    return totp.totp_at(secret, totp.time_step() + offset)


async def _reset_step(admin: AsyncEngine, email: str) -> None:
    """Izinkan kode langkah berjalan dipakai lagi (test memakai waktu nyata)."""
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "UPDATE user_mfa SET last_used_step = NULL "
                "WHERE user_id = (SELECT id FROM users WHERE email = :e)"
            ),
            {"e": email},
        )


async def _enroll(
    http: httpx.AsyncClient, email: str, admin: AsyncEngine
) -> tuple[str, list[str], str]:
    """Login → setup → activate. Mengembalikan (secret, kode pemulihan, access token baru)."""
    login = await _login(http, email)
    assert login.status_code == 200, login.text
    headers = _bearer(login)
    setup = await http.post(f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD})
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    activate = await http.post(
        f"{API}/mfa/totp/activate",
        headers=headers,
        json={"password": PASSWORD, "code": _code(secret)},
    )
    assert activate.status_code == 200, activate.text
    body = activate.json()
    await _reset_step(admin, email)
    return secret, body["recovery_codes"], body["access_token"]


async def _challenge(http: httpx.AsyncClient, email: str, **extra: Any) -> str:
    response = await _login(http, email, **extra)
    assert response.status_code == 200, response.text
    return str(response.json()["mfa_token"])


async def _verify(http: httpx.AsyncClient, token: str, **body: str) -> httpx.Response:
    return await http.post(f"{API}/mfa/verify", json={"mfa_token": token, **body})


async def _events(admin: AsyncEngine, email: str) -> list[str]:
    async with admin.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT e.event_type FROM security_events e JOIN users u ON u.id = e.user_id "
                "WHERE u.email = :e ORDER BY e.occurred_at, e.id"
            ),
            {"e": email},
        )
        return [r[0] for r in rows]


# ------------------------------------------------------------------------------------ pendaftaran


async def test_setup_stores_encrypted_secret_and_activate_returns_recovery_codes_once(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine, codec: AccessTokenCodec
) -> None:
    email = await _new_user(factory)
    headers = _bearer(await _login(client, email))
    other = await _login(client, email)  # sesi kedua → harus dicabut saat aktivasi
    setup = await client.post(f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD})
    assert setup.status_code == 200 and setup.headers["cache-control"] == "no-store"
    secret, uri = setup.json()["secret"], setup.json()["otpauth_uri"]
    assert uri.startswith("otpauth://totp/") and f"secret={secret}" in uri

    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT pending_secret_enc, secret_enc, enabled_at FROM user_mfa "
                    "WHERE user_id = (SELECT id FROM users WHERE email = :e)"
                ),
                {"e": email},
            )
        ).one()
    pending = bytes(row[0])
    assert row[1] is None and row[2] is None
    assert secret.encode() not in pending and pending[0] == 1  # terenkripsi, berversi
    status = await client.get(f"{API}/mfa/status", headers=headers)
    assert status.json() == {
        "enabled": False,
        "required": False,
        "setup_pending": True,
        "enabled_at": None,
        "recovery_codes_remaining": 0,
    }

    wrong = await client.post(
        f"{API}/mfa/totp/activate", headers=headers, json={"password": PASSWORD, "code": "000000"}
    )
    assert wrong.status_code == 400 and wrong.json()["code"] == "auth.mfa_invalid_code"
    ok = await client.post(
        f"{API}/mfa/totp/activate",
        headers=headers,
        json={"password": PASSWORD, "code": _code(secret)},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert len(body["recovery_codes"]) == 10 and len(set(body["recovery_codes"])) == 10
    claims = codec.decode(body["access_token"])
    assert claims.amr == ("pwd", "otp") and not claims.mfa_setup
    assert (
        await client.get(f"{API}/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    ).status_code == 200
    # Sesi lain dicabut; sesi saat ini tetap hidup.
    assert (await client.get(f"{API}/me", headers=_bearer(other))).status_code == 401

    status = (await client.get(f"{API}/mfa/status", headers=headers)).json()
    assert status["enabled"] is True and status["recovery_codes_remaining"] == 10
    assert "secret" not in status and "recovery_codes" not in status
    # Setelah aktif, secret & kode tidak pernah ditampilkan lagi.
    again = await client.post(f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD})
    assert again.status_code == 409 and again.json()["code"] == "auth.mfa_already_enabled"
    assert secret not in again.text
    events = await _events(admin_engine, email)
    assert (
        "mfa.setup_started" in events
        and "mfa.enabled" in events
        and "mfa.activation_failed" in events
    )

    # Secret aktif terenkripsi dengan AAD yang mengikat user.
    async with admin_engine.connect() as conn:
        enc, uid = (
            await conn.execute(
                text(
                    "SELECT m.secret_enc, m.user_id FROM user_mfa m "
                    "JOIN users u ON u.id = m.user_id "
                    "WHERE u.email = :e"
                ),
                {"e": email},
            )
        ).one()
    cipher = get_field_cipher()
    assert cipher.decrypt_str(bytes(enc), f"user_mfa.totp_secret:{uid}") == secret
    assert secret.encode() not in bytes(enc)


async def test_activate_without_setup_is_rejected(
    client: httpx.AsyncClient, factory: Factory
) -> None:
    headers = _bearer(await _login(client, await _new_user(factory)))
    response = await client.post(
        f"{API}/mfa/totp/activate", headers=headers, json={"password": PASSWORD, "code": "123456"}
    )
    assert response.status_code == 409 and response.json()["code"] == "auth.mfa_setup_not_started"


async def test_mfa_endpoints_require_authentication(client: httpx.AsyncClient) -> None:
    for method, path in (
        ("GET", "/mfa/status"),
        ("POST", "/mfa/totp/setup"),
        ("POST", "/mfa/totp/activate"),
        ("POST", "/mfa/totp/disable"),
        ("POST", "/mfa/recovery-codes/regenerate"),
    ):
        assert (await client.request(method, f"{API}{path}", json={})).status_code == 401


# ------------------------------------------------------------------------------------------ login


async def test_login_with_mfa_issues_no_tokens_until_code_is_valid(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine, codec: AccessTokenCodec
) -> None:
    email = await _new_user(factory)
    secret, _, _ = await _enroll(client, email, admin_engine)
    response = await _login(client, email)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"mfa_required", "mfa_token", "expires_in"}
    assert body["mfa_required"] is True and body["expires_in"] == 300
    assert "set-cookie" not in response.headers and response.headers["cache-control"] == "no-store"
    # Tantangan bukan kredensial akses.
    assert (
        await client.get(f"{API}/me", headers={"Authorization": f"Bearer {body['mfa_token']}"})
    ).status_code == 401
    # ... termasuk untuk PATCH /me (sesi MFA belum terverifikasi).
    assert (
        await client.patch(
            f"{API}/me",
            json={"locale": "en"},
            headers={"Authorization": f"Bearer {body['mfa_token']}"},
        )
    ).status_code == 401
    async with admin_engine.connect() as conn:
        sessions = await conn.scalar(
            text(
                "SELECT count(*) FROM auth_sessions s JOIN users u ON u.id = s.user_id "
                "WHERE u.email = :e AND s.revoked_at IS NULL AND NOT s.mfa_verified"
            ),
            {"e": email},
        )
    assert sessions == 0

    ok = await _verify(client, body["mfa_token"], code=_code(secret))
    assert ok.status_code == 200, ok.text
    tokens = ok.json()
    assert tokens["user"]["email"] == email and "refresh_token" in ok.headers["set-cookie"]
    claims = codec.decode(tokens["access_token"])
    assert claims.amr == ("pwd", "otp") and claims.mfa_setup is False
    assert (await client.get(f"{API}/me", headers=_bearer(ok))).status_code == 200
    assert "login.mfa_challenge" in await _events(admin_engine, email)

    # Refresh mempertahankan amr sesi.
    refreshed = await client.post(f"{API}/refresh", headers={"X-CSRF-Protection": "1"})
    assert refreshed.status_code == 200
    assert codec.decode(refreshed.json()["access_token"]).amr == ("pwd", "otp")


async def test_verify_mobile_client_returns_refresh_token_in_body(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    secret, _, _ = await _enroll(client, email, admin_engine)
    token = await _challenge(client, email, client="mobile")
    ok = await _verify(client, token, code=_code(secret))
    assert ok.status_code == 200 and ok.json()["refresh_token"]
    assert "set-cookie" not in ok.headers


async def test_wrong_password_with_mfa_user_gets_no_challenge(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    await _enroll(client, email, admin_engine)
    response = await _login(client, email, "salah sekali password")
    assert response.status_code == 401 and "mfa_token" not in response.text


async def test_wrong_code_attempts_are_limited_per_challenge_and_per_user(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    secret, _, _ = await _enroll(client, email, admin_engine)
    token = await _challenge(client, email)
    for _ in range(5):
        bad = await _verify(client, token, code="000000")
        assert bad.status_code == 401 and bad.json()["code"] == "auth.mfa_invalid_code"
    # Jatah tantangan habis: kode benar pun ditolak dengan token yang sama.
    dead = await _verify(client, token, code=_code(secret))
    assert dead.status_code == 401 and dead.json()["code"] == "auth.mfa_invalid_challenge"
    # Kegagalan beruntun menghitung per user: tantangan baru terkena lockout progresif.
    fresh = await _challenge(client, email)
    locked = await _verify(client, fresh, code=_code(secret))
    assert locked.status_code == 429 and locked.json()["code"] == "auth.too_many_attempts"
    assert int(locked.headers["retry-after"]) >= 1
    events = await _events(admin_engine, email)
    assert events.count("mfa.failed") == 5 and "mfa.blocked" in events
    # Lockout berakhir → kode benar diterima.
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE auth_throttles SET locked_until = now() - interval '1 s'"))
    assert (await _verify(client, fresh, code=_code(secret))).status_code == 200


async def test_expired_and_reused_and_unknown_mfa_token(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    secret, _, _ = await _enroll(client, email, admin_engine)
    expired = await _challenge(client, email)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE mfa_challenges SET expires_at = now() - interval '1 s' "
                "WHERE used_at IS NULL"
            )
        )
    response = await _verify(client, expired, code=_code(secret))
    assert response.status_code == 401 and response.json()["code"] == "auth.mfa_invalid_challenge"

    token = await _challenge(client, email)
    assert (await _verify(client, token, code=_code(secret))).status_code == 200
    again = await _verify(client, token, code=_code(secret))  # sekali pakai
    assert again.status_code == 401 and again.json()["code"] == "auth.mfa_invalid_challenge"
    unknown = await _verify(client, "x" * 43, code=_code(secret))
    assert unknown.json() == again.json()
    too_long = await _verify(client, "x" * 500, code=_code(secret))
    assert too_long.status_code == 401


async def test_totp_code_cannot_be_replayed(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    secret, _, _ = await _enroll(client, email, admin_engine)
    code = _code(secret)
    assert (await _verify(client, await _challenge(client, email), code=code)).status_code == 200
    replay = await _verify(client, await _challenge(client, email), code=code)
    assert replay.status_code == 401 and replay.json()["code"] == "auth.mfa_invalid_code"


async def test_verify_requires_exactly_one_of_code_or_recovery_code(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    await _enroll(client, email, admin_engine)
    token = await _challenge(client, email)
    for body in ({}, {"code": "123456", "recovery_code": "AAAAA-BBBBB-CCCCC-DDDDD"}):
        response = await _verify(client, token, **body)
        assert response.status_code == 422
        assert "123456" not in response.text and "AAAAA" not in response.text


async def test_recovery_code_is_single_use_and_stored_only_as_hash(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    _, codes, _ = await _enroll(client, email, admin_engine)
    async with admin_engine.connect() as conn:
        dump = " ".join(
            str(r) for r in await conn.execute(text("SELECT * FROM mfa_recovery_codes"))
        )
    assert all(c.replace("-", "") not in dump and c not in dump for c in codes)

    ok = await _verify(client, await _challenge(client, email), recovery_code=codes[0])
    assert ok.status_code == 200
    reuse = await _verify(client, await _challenge(client, email), recovery_code=codes[0])
    assert reuse.status_code == 401 and reuse.json()["code"] == "auth.mfa_invalid_code"
    # Format dinormalisasi (huruf kecil, tanpa tanda hubung) tetap kode yang sama → tetap ditolak.
    again = await _verify(
        client, await _challenge(client, email), recovery_code=codes[0].lower().replace("-", "")
    )
    assert again.status_code == 401
    other = await _verify(client, await _challenge(client, email), recovery_code=codes[1])
    assert other.status_code == 200
    events = await _events(admin_engine, email)
    assert events.count("mfa.recovery_code_used") == 2


async def test_concurrent_recovery_code_use_succeeds_once(
    app: Any, ip: str, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    async with _client(app, ip) as setup_client:
        _, codes, _ = await _enroll(setup_client, email, admin_engine)
        tokens = [await _challenge(setup_client, email) for _ in range(4)]
    clients = [_client(app, ip) for _ in tokens]
    try:
        responses = await asyncio.gather(
            *(_verify(c, t, recovery_code=codes[0]) for c, t in zip(clients, tokens, strict=True))
        )
    finally:
        await asyncio.gather(*(c.aclose() for c in clients))
    assert sorted(r.status_code for r in responses).count(200) == 1
    assert {r.status_code for r in responses} <= {200, 401, 429}


async def test_inactive_user_cannot_complete_challenge(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    secret, _, _ = await _enroll(client, email, admin_engine)
    token = await _challenge(client, email)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET is_active = false WHERE email = :e"), {"e": email}
        )
    response = await _verify(client, token, code=_code(secret))
    assert response.status_code == 401 and response.json()["code"] == "auth.mfa_invalid_challenge"


# ------------------------------------------------------------------------------ pendaftaran paksa


async def test_forced_enrollment_blocks_every_other_endpoint(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine, codec: AccessTokenCodec
) -> None:
    email = await _new_user(factory)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET mfa_required = true WHERE email = :e"), {"e": email}
        )
    login = await _login(client, email)
    assert login.status_code == 200 and codec.decode(login.json()["access_token"]).mfa_setup
    headers = _bearer(login)

    for method, path in (
        ("GET", "/sessions"),
        ("DELETE", f"/sessions/{uuid7()}"),
        ("POST", "/sessions/revoke-others"),
        ("POST", "/mfa/totp/disable"),
        ("POST", "/mfa/recovery-codes/regenerate"),
    ):
        blocked = await client.request(method, f"{API}{path}", headers=headers, json={})
        assert blocked.status_code == 403, (method, path, blocked.text)
        assert blocked.json()["code"] == "auth.mfa_setup_required"
    # Boleh: me, status, logout (dan setup/activate).
    assert (await client.get(f"{API}/me", headers=headers)).status_code == 200
    status = await client.get(f"{API}/mfa/status", headers=headers)
    assert status.json()["required"] is True and status.json()["enabled"] is False
    # Refresh tetap membawa klaim selama belum mendaftar.
    refreshed = await client.post(f"{API}/refresh", headers={"X-CSRF-Protection": "1"})
    assert codec.decode(refreshed.json()["access_token"]).mfa_setup is True

    setup = await client.post(f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD})
    activate = await client.post(
        f"{API}/mfa/totp/activate",
        headers=headers,
        json={"password": PASSWORD, "code": _code(setup.json()["secret"])},
    )
    assert activate.status_code == 200
    new_headers = {"Authorization": f"Bearer {activate.json()['access_token']}"}
    assert (await client.get(f"{API}/sessions", headers=new_headers)).status_code == 200
    # Token lama dengan klaim basi juga tidak mengunci user lagi setelah MFA aktif.
    assert (await client.get(f"{API}/sessions", headers=headers)).status_code == 200


async def test_required_user_cannot_disable_mfa(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET mfa_required = true WHERE email = :e"), {"e": email}
        )
    secret, _, access = await _enroll(client, email, admin_engine)
    response = await client.post(
        f"{API}/mfa/totp/disable",
        headers={"Authorization": f"Bearer {access}"},
        json={"password": PASSWORD, "code": _code(secret)},
    )
    assert response.status_code == 403 and response.json()["code"] == "auth.mfa_required_by_policy"


# ----------------------------------------------------------------------------- disable/regenerate


async def test_disable_requires_password_and_code(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    secret, codes, access = await _enroll(client, email, admin_engine)
    headers = {"Authorization": f"Bearer {access}"}
    url = f"{API}/mfa/totp/disable"
    assert (await client.post(url, headers=headers, json={"password": PASSWORD})).status_code == 422
    assert (
        await client.post(url, headers=headers, json={"code": _code(secret)})
    ).status_code == 422
    bad_password = await client.post(
        url, headers=headers, json={"password": "salah sekali password", "code": _code(secret)}
    )
    bad_code = await client.post(
        url, headers=headers, json={"password": PASSWORD, "code": "000000"}
    )
    assert bad_password.status_code == bad_code.status_code == 403
    assert bad_password.json() == bad_code.json()
    assert bad_code.json()["code"] == "auth.mfa_reauth_failed"
    assert (await client.get(f"{API}/mfa/status", headers=headers)).json()["enabled"] is True
    # Password salah tidak mengonsumsi kode TOTP.
    other = await _login(client, email)  # sesi lain: harus dicabut saat disable
    assert other.json().get("mfa_token")
    ok = await client.post(url, headers=headers, json={"password": PASSWORD, "code": _code(secret)})
    assert ok.status_code == 204, ok.text
    status = (await client.get(f"{API}/mfa/status", headers=headers)).json()
    assert status["enabled"] is False and status["recovery_codes_remaining"] == 0
    # Login kembali tanpa faktor kedua; kode pemulihan lama tak berlaku lagi.
    assert "access_token" in (await _login(client, email)).json()
    async with admin_engine.connect() as conn:
        live = await conn.scalar(
            text(
                "SELECT count(*) FROM mfa_recovery_codes r JOIN users u ON u.id = r.user_id "
                "WHERE u.email = :e AND r.used_at IS NULL"
            ),
            {"e": email},
        )
        secret_left = await conn.scalar(
            text(
                "SELECT secret_enc FROM user_mfa m JOIN users u ON u.id = m.user_id "
                "WHERE u.email = :e"
            ),
            {"e": email},
        )
    assert live == 0 and secret_left is None
    events = await _events(admin_engine, email)
    assert "mfa.disabled" in events and "mfa.reauth_failed" in events
    assert codes


async def test_disable_with_recovery_code_instead_of_totp(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    _, codes, access = await _enroll(client, email, admin_engine)
    response = await client.post(
        f"{API}/mfa/totp/disable",
        headers={"Authorization": f"Bearer {access}"},
        json={"password": PASSWORD, "recovery_code": codes[3]},
    )
    assert response.status_code == 204


async def test_disable_when_not_enabled(client: httpx.AsyncClient, factory: Factory) -> None:
    headers = _bearer(await _login(client, await _new_user(factory)))
    response = await client.post(
        f"{API}/mfa/totp/disable", headers=headers, json={"password": PASSWORD, "code": "123456"}
    )
    assert response.status_code == 409 and response.json()["code"] == "auth.mfa_not_enabled"


async def test_regenerate_recovery_codes_requires_reauth_and_invalidates_old(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    secret, old, access = await _enroll(client, email, admin_engine)
    headers = {"Authorization": f"Bearer {access}"}
    url = f"{API}/mfa/recovery-codes/regenerate"
    denied = await client.post(
        url, headers=headers, json={"password": "salah sekali password", "code": _code(secret)}
    )
    assert denied.status_code == 403
    ok = await client.post(url, headers=headers, json={"password": PASSWORD, "code": _code(secret)})
    assert ok.status_code == 200 and ok.headers["cache-control"] == "no-store"
    new = ok.json()["recovery_codes"]
    assert len(new) == 10 and not set(new) & set(old)
    status = (await client.get(f"{API}/mfa/status", headers=headers)).json()
    assert status["recovery_codes_remaining"] == 10
    stale = await _verify(client, await _challenge(client, email), recovery_code=old[0])
    assert stale.status_code == 401
    assert (
        await _verify(client, await _challenge(client, email), recovery_code=new[0])
    ).status_code == 200
    assert "mfa.recovery_codes_regenerated" in await _events(admin_engine, email)


# ------------------------------------------------------------------------------------- kebocoran


async def test_secrets_never_reach_logs_events_or_later_responses(
    client: httpx.AsyncClient,
    factory: Factory,
    admin_engine: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    email = await _new_user(factory)
    login = await _login(client, email)
    headers = _bearer(login)
    setup = await client.post(f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD})
    secret = setup.json()["secret"]
    code = _code(secret)
    activate = await client.post(
        f"{API}/mfa/totp/activate", headers=headers, json={"password": PASSWORD, "code": code}
    )
    codes = activate.json()["recovery_codes"]
    await _reset_step(admin_engine, email)
    token = await _challenge(client, email)
    bad = await _verify(client, token, code="000000")
    ok = await _verify(client, token, recovery_code=codes[0])
    status = await client.get(f"{API}/mfa/status", headers=headers)
    me = await client.get(f"{API}/me", headers=headers)

    secrets_ = [secret, *codes, token, PASSWORD]
    for needle in secrets_:
        assert needle not in caplog.text
    for response in (bad, ok, status, me):
        for needle in (secret, *codes):
            assert needle not in response.text
    async with admin_engine.connect() as conn:
        details = " ".join(
            str(r[0]) for r in await conn.execute(text("SELECT details::text FROM security_events"))
        )
    for needle in (secret, *codes, token):
        assert needle not in details


# ------------------------------------------------------------------------------ review security 1


async def test_setup_and_activate_require_current_password(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Token curian tanpa password tidak bisa mendaftarkan authenticator penyerang."""
    email = await _new_user(factory)
    headers = _bearer(await _login(client, email))
    setup_url, activate_url = f"{API}/mfa/totp/setup", f"{API}/mfa/totp/activate"
    assert (await client.post(setup_url, headers=headers)).status_code == 422
    assert (await client.post(setup_url, headers=headers, json={})).status_code == 422
    denied = await client.post(
        setup_url, headers=headers, json={"password": "salah sekali password"}
    )
    assert denied.status_code == 403 and denied.json()["code"] == "auth.mfa_reauth_failed"
    async with admin_engine.connect() as conn:
        rows = await conn.scalar(
            text(
                "SELECT count(*) FROM user_mfa m JOIN users u ON u.id = m.user_id "
                "WHERE u.email = :e"
            ),
            {"e": email},
        )
    assert rows == 0  # tidak ada secret pending

    setup = await client.post(setup_url, headers=headers, json={"password": PASSWORD})
    code = _code(setup.json()["secret"])
    assert (
        await client.post(activate_url, headers=headers, json={"code": code})
    ).status_code == 422
    bad = await client.post(
        activate_url, headers=headers, json={"password": "salah sekali password", "code": code}
    )
    assert bad.status_code == 403 and bad.json()["code"] == "auth.mfa_reauth_failed"
    status = (await client.get(f"{API}/mfa/status", headers=headers)).json()
    assert status["enabled"] is False
    events = await _events(admin_engine, email)
    assert events.count("mfa.reauth_failed") == 2 and "mfa.setup_started" in events


async def test_setup_password_failures_share_user_lockout(
    client: httpx.AsyncClient, factory: Factory
) -> None:
    headers = _bearer(await _login(client, await _new_user(factory)))
    for _ in range(5):
        r = await client.post(
            f"{API}/mfa/totp/setup", headers=headers, json={"password": "salah sekali password"}
        )
        assert r.status_code == 403
    locked = await client.post(
        f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD}
    )
    assert locked.status_code == 429


async def _fail_count(admin: AsyncEngine, namespace: str, email: str) -> int | None:
    from app.modules.auth.services import _bucket

    async with admin.connect() as conn:
        uid = await conn.scalar(text("SELECT id FROM users WHERE email = :e"), {"e": email})
        bucket = _bucket(namespace, str(uid))
        return await conn.scalar(
            text("SELECT count FROM auth_throttles WHERE bucket = :b"), {"b": bucket}
        )


async def test_activate_uses_exactly_one_totp_attempt_per_call(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    headers = _bearer(await _login(client, email))
    url = f"{API}/mfa/totp/activate"
    await client.post(f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD})
    for expected in (1, 2, 3):
        bad = await client.post(url, headers=headers, json={"password": PASSWORD, "code": "000000"})
        assert bad.status_code == 400
        assert await _fail_count(admin_engine, "mfa-fail", email) == expected


async def test_password_reauth_success_does_not_reset_totp_guess_counter(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    headers = _bearer(await _login(client, email))
    url = f"{API}/mfa/totp/activate"
    setup = await client.post(f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD})
    secret = setup.json()["secret"]
    # Setiap panggilan lolos re-auth password (sukses), tetapi tebakan TOTP salah.
    for _ in range(5):
        await client.post(url, headers=headers, json={"password": PASSWORD, "code": "000000"})
    assert await _fail_count(admin_engine, "mfa-fail", email) == 5
    # Password benar berulang tidak membuka kunci: kode benar pun tetap 429.
    locked = await client.post(
        url, headers=headers, json={"password": PASSWORD, "code": _code(secret)}
    )
    assert locked.status_code == 429 and locked.json()["code"] == "auth.too_many_attempts"
    assert await _fail_count(admin_engine, "mfa-fail", email) == 5


async def test_disable_wrong_password_counts_mfa_pw_not_mfa_fail(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    secret, _, token = await _enroll(client, email, admin_engine)
    headers = {"Authorization": f"Bearer {token}"}
    bad = await client.post(
        f"{API}/mfa/totp/disable",
        headers=headers,
        json={"password": "salah sekali password", "code": _code(secret)},
    )
    assert bad.status_code == 403 and bad.json()["code"] == "auth.mfa_reauth_failed"
    assert await _fail_count(admin_engine, "mfa-pw", email) == 1
    assert await _fail_count(admin_engine, "mfa-fail", email) is None


async def test_mfa_required_takes_effect_immediately_from_db(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    email = await _new_user(factory)
    headers = _bearer(await _login(client, email))  # token terbit tanpa klaim mfa_setup
    assert (await client.get(f"{API}/sessions", headers=headers)).status_code == 200
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET mfa_required = true WHERE email = :e"), {"e": email}
        )
    blocked = await client.get(f"{API}/sessions", headers=headers)
    assert blocked.status_code == 403 and blocked.json()["code"] == "auth.mfa_setup_required"
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET mfa_required = false WHERE email = :e"), {"e": email}
        )
    assert (await client.get(f"{API}/sessions", headers=headers)).status_code == 200


async def test_unavailable_field_key_maps_to_503(
    app: Any, client: httpx.AsyncClient, factory: Factory
) -> None:
    from app.core.security.field_crypto import FieldCipher

    headers = _bearer(await _login(client, await _new_user(factory)))
    app.dependency_overrides[get_field_cipher] = lambda: FieldCipher.unavailable("tidak ada kunci")
    response = await client.post(
        f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD}
    )
    assert response.status_code == 503
    assert response.json()["code"] == "security.crypto_unavailable"
    assert "kunci" not in response.text.lower().replace("fitur", "")
    # Login tanpa MFA tetap jalan.
    assert (await client.get(f"{API}/me", headers=headers)).status_code == 200


async def test_secret_is_reencrypted_with_active_key_after_successful_verify(
    app: Any, client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    import base64

    from app.core.security.field_crypto import DEV_KEY, DEV_KEY_ID, FieldCipher, parse_keys

    email = await _new_user(factory)
    secret, _, _ = await _enroll(client, email, admin_engine)  # dienkripsi dengan kunci dev
    new_key = base64.b64encode(b"N" * 32).decode()
    rotated = FieldCipher([*parse_keys(f"k9:{new_key}"), (DEV_KEY_ID, DEV_KEY)])
    app.dependency_overrides[get_field_cipher] = lambda: rotated
    ok = await _verify(client, await _challenge(client, email), code=_code(secret))
    assert ok.status_code == 200
    async with admin_engine.connect() as conn:
        enc, uid = (
            await conn.execute(
                text(
                    "SELECT m.secret_enc, m.user_id FROM user_mfa m "
                    "JOIN users u ON u.id = m.user_id WHERE u.email = :e"
                ),
                {"e": email},
            )
        ).one()
    blob = bytes(enc)
    assert blob[2 : 2 + blob[1]] == b"k9"
    assert rotated.decrypt_str(blob, f"user_mfa.totp_secret:{uid}") == secret


# ------------------------------------------------------------------ sesi dicabut di tengah re-auth

_REVOKE = (
    "UPDATE auth_sessions SET revoked_at = now(), revoked_reason = 'revoked' "
    "WHERE revoked_at IS NULL AND user_id = (SELECT id FROM users WHERE email = :e)"
)
_EXPIRE = (
    "UPDATE auth_sessions SET expires_at = now() - interval '1 second' "
    "WHERE user_id = (SELECT id FROM users WHERE email = :e)"
)


def _during_hashing(
    monkeypatch: pytest.MonkeyPatch, admin: AsyncEngine, email: str, sql: str = _REVOKE
) -> None:
    """Selama Argon2 (transaksi service sudah di-commit), transaksi lain yang nyata mencabut atau
    mengedaluwarsakan sesi user, seperti "cabut semua sesi lain" dari perangkat lain (#189)."""
    from app.modules.auth import mfa_service

    real = mfa_service.run_in_hasher

    async def interfering(fn: Any, *args: Any) -> Any:
        async with admin.begin() as conn:
            await conn.execute(text(sql), {"e": email})
        return await real(fn, *args)

    monkeypatch.setattr(mfa_service, "run_in_hasher", interfering)


async def _mfa_row(admin: AsyncEngine, email: str) -> tuple[Any, ...] | None:
    """(enabled, ada secret, ada pending, last_used_step, id kode pemulihan aktif) atau None."""
    async with admin.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT m.enabled_at IS NOT NULL, m.secret_enc IS NOT NULL, "
                    "m.pending_secret_enc IS NOT NULL, m.last_used_step, "
                    "(SELECT array_agg(r.id ORDER BY r.id) FROM mfa_recovery_codes r "
                    " WHERE r.user_id = m.user_id AND r.used_at IS NULL) "
                    "FROM user_mfa m JOIN users u ON u.id = m.user_id WHERE u.email = :e"
                ),
                {"e": email},
            )
        ).one_or_none()
    return None if row is None else tuple(row)


async def test_setup_fails_when_session_is_revoked_during_reauth(
    client: httpx.AsyncClient,
    factory: Factory,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = await _new_user(factory)
    headers = _bearer(await _login(client, email))
    _during_hashing(monkeypatch, admin_engine, email)
    setup = await client.post(f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD})
    assert setup.status_code == 401, setup.text
    assert await _mfa_row(admin_engine, email) is None  # tidak ada secret pending
    events = await _events(admin_engine, email)
    assert "mfa.reauth_aborted" in events and "mfa.setup_started" not in events


@pytest.mark.parametrize("sql", [_REVOKE, _EXPIRE], ids=["revoked", "expired"])
async def test_activate_fails_when_session_ends_during_reauth(
    client: httpx.AsyncClient,
    factory: Factory,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    sql: str,
) -> None:
    email = await _new_user(factory)
    headers = _bearer(await _login(client, email))
    setup = await client.post(f"{API}/mfa/totp/setup", headers=headers, json={"password": PASSWORD})
    assert setup.status_code == 200, setup.text
    before = await _mfa_row(admin_engine, email)
    _during_hashing(monkeypatch, admin_engine, email, sql)
    activate = await client.post(
        f"{API}/mfa/totp/activate",
        headers=headers,
        json={"password": PASSWORD, "code": _code(setup.json()["secret"])},
    )
    assert activate.status_code == 401, activate.text
    assert await _mfa_row(admin_engine, email) == before  # masih pending, tanpa kode pemulihan
    assert await _fail_count(admin_engine, "mfa-fail", email) is None  # kode tidak dicoba
    events = await _events(admin_engine, email)
    assert "mfa.reauth_aborted" in events and "mfa.enabled" not in events


@pytest.mark.parametrize("path", ["totp/disable", "recovery-codes/regenerate"])
@pytest.mark.parametrize("factor", ["code", "recovery_code"])
async def test_manage_fails_when_session_is_revoked_during_reauth(
    client: httpx.AsyncClient,
    factory: Factory,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    factor: str,
) -> None:
    email = await _new_user(factory)
    secret, codes, access = await _enroll(client, email, admin_engine)
    before = await _mfa_row(admin_engine, email)
    fails_before = await _fail_count(admin_engine, "mfa-fail", email)
    _during_hashing(monkeypatch, admin_engine, email)
    second = _code(secret) if factor == "code" else codes[0]
    response = await client.post(
        f"{API}/mfa/{path}",
        headers={"Authorization": f"Bearer {access}"},
        json={"password": PASSWORD, factor: second},
    )
    assert response.status_code == 401, response.text
    # Faktor kedua belum diperiksa: langkah TOTP, kode pemulihan, dan penghitung tebakan utuh.
    assert await _mfa_row(admin_engine, email) == before
    assert await _fail_count(admin_engine, "mfa-fail", email) == fails_before
    events = await _events(admin_engine, email)
    assert "mfa.reauth_aborted" in events
    assert not {"mfa.disabled", "mfa.recovery_codes_regenerated", "mfa.recovery_code_used"} & set(
        events
    )


async def test_challenge_issued_before_password_change_is_rejected(
    client: httpx.AsyncClient, factory: Factory, admin_engine: AsyncEngine
) -> None:
    """Tantangan dari password lama tidak bisa dipakai setelah password diganti (review #189)."""
    email = await _new_user(factory)
    secret, _, _ = await _enroll(client, email, admin_engine)
    stale = await _challenge(client, email)
    async with admin_engine.begin() as conn:  # ganti password di transaksi lain, setelah tantangan
        await conn.execute(
            text("UPDATE users SET password_changed_at = now() WHERE email = :e"), {"e": email}
        )
    rejected = await _verify(client, stale, code=_code(secret))
    assert rejected.status_code == 401 and rejected.json()["code"] == "auth.mfa_invalid_challenge"
    fresh = await _challenge(client, email)  # tantangan baru setelah ganti password tetap jalan
    assert (await _verify(client, fresh, code=_code(secret))).status_code == 200


async def test_password_reset_removes_mfa_only_until_the_email_is_proven(
    client: httpx.AsyncClient, factory: Factory, mailer: MemoryMailer, admin_engine: AsyncEngine
) -> None:
    """#289: akun yang dibuat orang lain lewat tautan undangan tidak mengunci pemilik emailnya."""

    async def reset(password: str) -> None:
        await client.post(f"{API}/password-reset/request", json={"email": email})
        await _flush(factory, mailer)
        body = {"token": _token_from(mailer), "new_password": password}
        done = await client.post(f"{API}/password-reset/confirm", json=body)
        assert done.status_code == 204, done.text
        await _flush(factory, mailer)

    async def recovery_left() -> Any:
        async with admin_engine.connect() as conn:
            sql = (
                "SELECT count(*) FROM mfa_recovery_codes r JOIN users u ON u.id = r.user_id "
                "WHERE u.email = :e AND r.used_at IS NULL"
            )
            return await conn.scalar(text(sql), {"e": email})

    email = await _new_user(factory, email_verified=False)
    _, _, planted = await _enroll(client, email, admin_engine)
    await reset("kata sandi pemilik asli")
    assert "dua langkah" in mailer.sent[-1].text
    stale = await client.get(f"{API}/me", headers={"Authorization": f"Bearer {planted}"})
    assert stale.status_code == 401  # sesi pemasang MFA ikut keluar
    login = await _login(client, email, "kata sandi pemilik asli")
    assert login.status_code == 200 and "access_token" in login.json()
    status = (await client.get(f"{API}/mfa/status", headers=_bearer(login))).json()
    assert (status["enabled"], status["setup_pending"]) == (False, False)
    assert await recovery_left() == 0
    assert (await _events(admin_engine, email)).count("mfa.disabled") == 1

    # Email sudah terbukti: MFA yang dipasang pemiliknya bertahan pada reset berikutnya.
    await reset(PASSWORD)
    await _enroll(client, email, admin_engine)
    await reset("kata sandi ketiga saya")
    assert "dua langkah" not in mailer.sent[-1].text
    assert "mfa_token" in (await _login(client, email, "kata sandi ketiga saya")).json()
    assert await recovery_left() == 10
    assert (await _events(admin_engine, email)).count("mfa.disabled") == 1
