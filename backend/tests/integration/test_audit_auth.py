"""Event auth ke `audit_log` lewat HTTP penuh + middleware konteks audit (ADR 0010 §4-5)."""

import json
import random
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.db import get_session
from app.core.ids import uuid7
from app.core.logging import JsonFormatter
from app.core.ports.providers import get_access_token_codec
from app.core.security.tokens import AccessTokenCodec
from app.main import create_app
from tests.integration.test_auth import PASSWORD, _bearer, _client, _login, _new_user, auth_tables
from tests.integration.test_org import org_tables

__all__ = ["auth_tables", "org_tables"]  # fixture sesi (grant tabel) diimpor ulang

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def http(
    session_factory: Factory, auth_tables: None
) -> AsyncIterator[tuple[httpx.AsyncClient, AccessTokenCodec, str]]:
    codec = AccessTokenCodec("t" * 48, 900)
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_access_token_codec] = lambda: codec
    ip = f"10.{random.randint(0, 255)}.{random.randint(0, 255)}.{random.randint(1, 254)}"  # noqa: S311
    async with _client(app, ip) as client:
        yield client, codec, ip


async def _audit_rows(admin: AsyncEngine, tenant: Any) -> list[dict[str, Any]]:
    async with admin.connect() as conn:
        result = await conn.execute(
            text("SELECT * FROM audit_log WHERE tenant_id = :t ORDER BY occurred_at"), {"t": tenant}
        )
        return [dict(r) for r in result.mappings()]


async def test_logout_with_tenant_claim_is_audited_with_request_metadata(
    http: tuple[httpx.AsyncClient, AccessTokenCodec, str],
    session_factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    client, codec, ip = http
    email = await _new_user(session_factory)
    login = await _login(client, email)
    assert login.status_code == 200
    async with admin_engine.connect() as conn:
        user_id, session_id = (
            await conn.execute(
                text(
                    "SELECT s.user_id, s.id FROM auth_sessions s JOIN users u ON u.id = s.user_id "
                    "WHERE u.email = :e"
                ),
                {"e": email.lower()},
            )
        ).one()
    tenant = uuid7()
    token = codec.issue(user_id, session_id, tenant_id=tenant)
    out = await client.post(
        "/api/v1/auth/logout",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Request-ID": "req-abc.123",
            "User-Agent": "T/1",
        },
    )
    assert out.status_code == 204
    (row,) = await _audit_rows(admin_engine, tenant)
    assert (row["action"], row["actor_user_id"], row["entity_id"]) == ("logout", user_id, user_id)
    assert (row["source"], row["ip"], row["request_id"], row["user_agent"]) == (
        "api",
        ip,
        "req-abc.123",
        "T/1",
    )


async def test_login_and_logout_without_tenant_stay_in_security_events_only(
    http: tuple[httpx.AsyncClient, AccessTokenCodec, str],
    session_factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    client, _, _ = http
    email = await _new_user(session_factory)
    async with admin_engine.connect() as conn:
        before = await conn.scalar(text("SELECT count(*) FROM audit_log"))
    bad = await _login(client, email, "salah-total-1234567")
    assert bad.status_code == 401
    login = await _login(client, email, PASSWORD)
    out = await client.post("/api/v1/auth/logout", headers=_bearer(login))
    assert out.status_code == 204
    async with admin_engine.connect() as conn:
        after = await conn.scalar(text("SELECT count(*) FROM audit_log"))
        events = (
            await conn.execute(
                text(
                    "SELECT event_type FROM security_events e JOIN users u ON u.id = e.user_id "
                    "WHERE u.email = :e"
                ),
                {"e": email.lower()},
            )
        ).scalars().all()  # fmt: skip
    assert after == before  # tenant tak diketahui → tidak ada baris audit_log (tanpa duplikasi)
    assert {"login.failed", "login.succeeded", "logout"} <= set(events)


async def test_audit_failure_never_undoes_logout_revoke(
    http: tuple[httpx.AsyncClient, AccessTokenCodec, str],
    session_factory: Factory,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.modules.auth import services

    # Alembic `fileConfig` (fixture migrasi) dapat menonaktifkan logger yang sudah ada.
    monkeypatch.setattr(services.logger, "disabled", False)

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(services, "record_auth_event", boom)
    client, codec, _ = http
    email = await _new_user(session_factory)
    login = await _login(client, email)
    async with admin_engine.connect() as conn:
        user_id, session_id = (
            await conn.execute(
                text(
                    "SELECT s.user_id, s.id FROM auth_sessions s JOIN users u ON u.id = s.user_id "
                    "WHERE u.email = :e"
                ),
                {"e": email.lower()},
            )
        ).one()
    tenant = uuid7()
    token = codec.issue(user_id, session_id, tenant_id=tenant)
    out = await client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert out.status_code == 204
    async with admin_engine.connect() as conn:
        revoked = await conn.scalar(
            text("SELECT revoked_at IS NOT NULL FROM auth_sessions WHERE id = :s"),
            {"s": session_id},
        )
    assert revoked is True
    assert (await client.get("/api/v1/auth/me", headers=_bearer(login))).status_code == 401
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "audit.write_failed"]
    assert record.__dict__["audit_action"] == "logout"
    line = JsonFormatter().format(record)
    assert json.loads(line)["exc_type"] == "RuntimeError"
    assert json.loads(line)["tenant_id"] == str(tenant)
    for personal in (email.lower(), str(user_id), token, "127.0.0.1", "python-httpx"):
        assert personal not in line
