# ruff: noqa: F811
"""Outbox email global + endpoint dispatch (#59), pada skema hasil migrasi dengan role uji.

Role aplikasi memegang persis grants migrasi 0004 (lihat `_auth_grants_sql` di test_auth).
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.adapters.mailer import MemoryMailer
from app.core.config import Settings, get_settings
from app.core.email_outbox import OutboxDispatcher, enqueue_email, register_template
from app.core.internal_api import get_outbox_sessions
from app.core.ports.mailer import EmailMessage, MailDeliveryError
from app.core.ports.providers import get_mailer
from app.main import create_app
from tests.integration.test_auth import Factory, auth_tables, factory  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

SECRET = "s" * 40
TOKEN = "tok-" + "Ab9" * 10  # token palsu dirakit saat runtime (bukan secret)
ADDRESS = "someone.private@example.com"


def _render(settings: Settings, recipient: str, params: dict[str, Any]) -> EmailMessage:
    return EmailMessage(to=(recipient,), subject="Test", text=f"link#{params['token']}")


register_template("test.token", _render)


class FlakyMailer:
    """Gagal `failures` kali (dengan pesan berisi token/alamat), lalu berhasil."""

    def __init__(self, failures: int, *, retryable: bool = True) -> None:
        self.failures = failures
        self.retryable = retryable
        self.sent: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        if self.failures > 0:
            self.failures -= 1
            raise MailDeliveryError(f"boom {ADDRESS} token={TOKEN}", retryable=self.retryable)
        self.sent.append(message)


@pytest.fixture(autouse=True)
async def _clean(factory: Factory, admin_engine: AsyncEngine) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE email_outbox SET status = 'dead', params = '{}'::jsonb "
                "WHERE status IN ('pending', 'sending')"
            )
        )


async def _enqueue(
    factory: Factory, *, expires_in: timedelta = timedelta(minutes=30), commit: bool = True
) -> Any:
    async with factory() as session:
        row = enqueue_email(
            session,
            template="test.token",
            recipient=ADDRESS,
            params={"token": TOKEN},
            expires_at=datetime.now(UTC) + expires_in,
        )
        await session.flush()
        row_id = row.id
        if commit:
            await session.commit()
        else:
            await session.rollback()
    return row_id


async def _row(admin: AsyncEngine, row_id: Any) -> Any:
    async with admin.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT status, attempts, params, last_error, sent_at, next_attempt_at "
                    "FROM email_outbox WHERE id = :i"
                ),
                {"i": row_id},
            )
        ).one_or_none()


def _dispatcher(factory: Factory, mailer: Any, **kw: Any) -> OutboxDispatcher:
    settings = Settings(_env_file=None, **kw)  # type: ignore[call-arg]
    return OutboxDispatcher(factory, mailer, settings)


async def test_rolled_back_action_leaves_no_email(
    factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    row_id = await _enqueue(factory, commit=False)
    assert await _row(admin_engine, row_id) is None
    mailer = MemoryMailer()
    result = await _dispatcher(factory, mailer).dispatch()
    assert result.claimed == 0 and mailer.sent == []


async def test_sent_row_drops_token_and_marks_sent(
    factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    row_id = await _enqueue(factory)
    before = await _row(admin_engine, row_id)
    assert before.params == {"token": TOKEN} and before.status == "pending"
    mailer = MemoryMailer()
    result = await _dispatcher(factory, mailer).dispatch()
    assert (result.claimed, result.sent) == (1, 1)
    assert mailer.sent[0].text == f"link#{TOKEN}"
    assert mailer.sent[0].idempotency_key == f"email-outbox-{row_id}"
    after = await _row(admin_engine, row_id)
    assert after.status == "sent" and after.params == {} and after.sent_at is not None
    assert (await _dispatcher(factory, mailer).dispatch()).claimed == 0  # tidak terkirim ganda


async def test_retry_with_backoff_then_success_and_redacted_error(
    factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    row_id = await _enqueue(factory)
    mailer = FlakyMailer(failures=1)
    result = await _dispatcher(factory, mailer).dispatch()
    assert (result.claimed, result.retried) == (1, 1)
    row = await _row(admin_engine, row_id)
    assert row.status == "pending" and row.attempts == 1
    assert row.next_attempt_at > datetime.now(UTC) + timedelta(seconds=30)  # backoff
    assert TOKEN not in row.last_error and ADDRESS not in row.last_error
    assert "[email]" in row.last_error or "redacted" in row.last_error
    # Belum jatuh tempo -> tidak diklaim; setelah jatuh tempo -> terkirim.
    assert (await _dispatcher(factory, mailer).dispatch()).claimed == 0
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE email_outbox SET next_attempt_at = now() - interval '1 s' WHERE id = :i"),
            {"i": row_id},
        )
    assert (await _dispatcher(factory, mailer).dispatch()).sent == 1
    row = await _row(admin_engine, row_id)
    assert (
        row.status == "sent" and row.attempts == 2 and row.params == {} and row.last_error is None
    )


async def test_max_attempts_and_permanent_errors_go_dead_and_drop_token(
    factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    row_id = await _enqueue(factory)
    mailer = FlakyMailer(failures=99)
    result = await _dispatcher(factory, mailer, outbox_max_attempts=1).dispatch()
    assert result.dead == 1
    row = await _row(admin_engine, row_id)
    assert row.status == "dead" and row.params == {} and TOKEN not in row.last_error
    permanent = await _enqueue(factory)
    result = await _dispatcher(factory, FlakyMailer(99, retryable=False)).dispatch()
    assert result.dead == 1
    assert (await _row(admin_engine, permanent)).status == "dead"


async def test_unknown_template_is_dead_without_token(
    factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    async with factory() as session:
        row = enqueue_email(
            session,
            template="nope",
            recipient=ADDRESS,
            params={"token": TOKEN},
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
        await session.commit()
        row_id = row.id
    result = await _dispatcher(factory, MemoryMailer()).dispatch()
    assert result.dead == 1
    row = await _row(admin_engine, row_id)
    assert row.params == {} and TOKEN not in row.last_error


async def test_expired_rows_are_not_sent_and_token_is_cleared(
    factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    row_id = await _enqueue(factory, expires_in=timedelta(seconds=-1))
    mailer = MemoryMailer()
    result = await _dispatcher(factory, mailer).dispatch()
    assert result.expired == 1 and result.claimed == 0 and mailer.sent == []
    row = await _row(admin_engine, row_id)
    assert row.status == "dead" and row.params == {} and "Expired" in row.last_error


async def test_stale_lease_is_reclaimed_and_scrub_catches_leftover_params(
    factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    row_id = await _enqueue(factory)
    async with admin_engine.begin() as conn:  # worker mati setelah klaim
        await conn.execute(
            text(
                "UPDATE email_outbox SET status = 'sending', attempts = 1, "
                "locked_until = now() - interval '1 s' WHERE id = :i"
            ),
            {"i": row_id},
        )
    mailer = MemoryMailer()
    assert (await _dispatcher(factory, mailer).dispatch()).sent == 1
    # Baris sent yang (karena bug/manual) masih memegang params -> dibersihkan.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE email_outbox SET params = CAST(:p AS jsonb) WHERE id = :i"),
            {"i": row_id, "p": '{"token": "x"}'},
        )
    await _dispatcher(factory, mailer).dispatch()
    assert (await _row(admin_engine, row_id)).params == {}


async def test_concurrent_dispatchers_do_not_double_send(
    factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    import asyncio

    for _ in range(6):
        await _enqueue(factory)
    mailer = MemoryMailer()
    results = await asyncio.gather(*(_dispatcher(factory, mailer).dispatch() for _ in range(3)))
    assert sum(r.sent for r in results) == 6 and len(mailer.sent) == 6


async def test_app_role_cannot_delete_outbox_rows(
    factory: Factory,
    admin_engine: AsyncEngine,
) -> None:
    await _enqueue(factory)
    async with factory() as session:
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(text("DELETE FROM email_outbox"))


# ------------------------------------------------------------------------------- endpoint


@pytest.fixture
async def client(factory: Factory) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()
    mailer = MemoryMailer()
    app.state.test_mailer = mailer
    app.dependency_overrides[get_outbox_sessions] = lambda: factory
    app.dependency_overrides[get_mailer] = lambda: mailer
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as c:
        c.app = app  # type: ignore[attr-defined]
        yield c


@pytest.fixture
def configured_secret(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("OUTBOX_DISPATCH_SECRET", SECRET)
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


URL = "/api/internal/email-outbox/dispatch"


async def test_dispatch_endpoint_disabled_without_secret(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OUTBOX_DISPATCH_SECRET", raising=False)
    get_settings.cache_clear()
    response = await client.post(URL, headers={"Authorization": f"Bearer {SECRET}"})
    assert response.status_code == 404
    monkeypatch.setenv("OUTBOX_DISPATCH_SECRET", "terlalu-pendek")
    get_settings.cache_clear()
    assert (
        await client.post(URL, headers={"Authorization": "Bearer terlalu-pendek"})
    ).status_code == 404
    get_settings.cache_clear()


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer salah"},
        {"Authorization": SECRET},
        {"Authorization": f"Basic {SECRET}"},
        {"Authorization": f"Bearer {SECRET}x"},
    ],
)
async def test_dispatch_endpoint_rejects_missing_or_wrong_secret(
    client: httpx.AsyncClient, configured_secret: None, headers: dict[str, str]
) -> None:
    response = await client.post(URL, headers=headers)
    assert response.status_code == 401
    assert SECRET not in response.text


async def test_dispatch_endpoint_sends_with_valid_secret(
    client: httpx.AsyncClient,
    configured_secret: None,
    factory: Factory,
) -> None:
    await _enqueue(factory)
    response = await client.post(URL, headers={"Authorization": f"Bearer {SECRET}"})
    assert response.status_code == 200
    assert response.json() == {"claimed": 1, "sent": 1, "retried": 0, "dead": 0, "expired": 0}
    assert len(client.app.state.test_mailer.sent) == 1  # type: ignore[attr-defined]
    assert (await client.get(URL)).status_code == 405  # hanya POST


async def test_dispatch_endpoint_not_in_openapi(client: httpx.AsyncClient) -> None:
    schema = (await client.get("/api/v1/openapi.json")).json()
    assert not any("internal" in path for path in schema["paths"])


async def test_recipient_masked_after_retention(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    old_sent = await _enqueue(factory)
    old_pending = await _enqueue(factory)
    fresh_sent = await _enqueue(factory)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE email_outbox SET status='sent', params='{}'::jsonb WHERE id IN (:a, :b)"),
            {"a": old_sent, "b": fresh_sent},
        )
        await conn.execute(
            text(
                "UPDATE email_outbox SET created_at = now() - interval '31 days' "
                "WHERE id IN (:a, :b)"
            ),
            {"a": old_sent, "b": old_pending},
        )
    await _dispatcher(factory, FlakyMailer(99)).dispatch()  # old_pending tak boleh disamarkan
    async with admin_engine.connect() as conn:
        rec = dict((await conn.execute(text("SELECT id, recipient FROM email_outbox"))).all())
    assert rec[old_sent] == "s***@example.com"
    assert rec[fresh_sent] == ADDRESS


async def test_unexpected_exception_stores_class_name_only(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    class Boom:
        async def send(self, message: EmailMessage) -> None:
            raise ValueError(f"private detail {ADDRESS}")

    row_id = await _enqueue(factory)
    await _dispatcher(factory, Boom()).dispatch()
    row = await _row(admin_engine, row_id)
    assert row.last_error == "UnexpectedMailError: ValueError"


async def test_item_skipped_when_lease_expired_mid_batch(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    row_id = await _enqueue(factory)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    real = datetime.now(UTC)
    calls = {"n": 0}

    def clock() -> datetime:
        calls["n"] += 1
        # panggilan 1 (expire), 2 (claim): nyata; berikutnya (cek lease): jauh di depan
        return real if calls["n"] <= 2 else real + timedelta(hours=1)

    mailer = MemoryMailer()
    await OutboxDispatcher(factory, mailer, settings, clock=clock).dispatch()
    assert mailer.sent == []
    row = await _row(admin_engine, row_id)
    assert row.status == "sending" and row.attempts == 1
