"""Notifikasi pada PostgreSQL + RLS (CORE-NTF-01/02/04, ADR 0017).

Acceptance criteria: (1) user hanya melihat notifikasinya sendiri (lintas tenant & antar-user di
tenant yang sama); (2) preferensi email mati -> tidak ada email/job; (3) event di jam tenang
ditunda sampai akhir jam tenang.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.adapters.jobs import MemoryJobQueue
from app.core.adapters.mailer import MemoryMailer
from app.core.adapters.realtime import MemoryRealtime
from app.core.config import get_settings
from app.core.db import get_session
from app.core.email_outbox import OutboxDispatcher
from app.core.ids import uuid7
from app.core.ports.providers import get_access_token_codec, get_job_queue, get_mailer, get_realtime
from app.core.security.tokens import AccessTokenCodec
from app.core.tenancy.context import tenant_context
from app.framework.errors import RecordNotFound
from app.main import create_app
from app.modules.iam import services as iam_services
from app.modules.notifications import controllers as ntf_controllers
from app.modules.notifications import jobs as ntf_jobs
from app.modules.notifications.errors import UnknownEventType
from app.modules.notifications.service import (
    EMAIL_JOB,
    NotificationService,
    PreferenceView,
    QuietHours,
    user_channel,
)
from tests.integration.iam_helpers import (
    World,
    add_member,
    app_session,
    build_world,
    tenant_headers,
)
from tests.integration.test_auth import _client, auth_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

Factory = async_sessionmaker[AsyncSession]
EVENT = "system.announcement"  # default: in_app + email
PAYLOAD = {"title": "Pengumuman", "message": "Isi pengumuman"}
# 23:00 WIB (UTC+7) 9 Des 2026; jam tenang 22:00-07:00 berakhir 07:00 WIB = 00:00 UTC 10 Des.
NIGHT = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)
NIGHT_END = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
NOON = datetime(2026, 12, 9, 5, 0, tzinfo=UTC)  # 12:00 WIB


@pytest.fixture
def factory(session_factory: Factory, iam_tables: None) -> Factory:  # noqa: F811
    return session_factory


@pytest.fixture
async def world(admin_engine: AsyncEngine, factory: Factory) -> World:
    return await build_world(admin_engine)


async def _member(admin: AsyncEngine, tenant_id: UUID) -> tuple[UUID, str]:
    user_id, email, *_ = await add_member(admin, tenant_id, permissions=[], scope_all=True)
    return user_id, email


class Env:
    def __init__(self, factory: Factory, queue: MemoryJobQueue, realtime: MemoryRealtime) -> None:
        self.factory = factory
        self.queue = queue
        self.realtime = realtime

    def service(self, session: AsyncSession, now: datetime = NOON) -> NotificationService:
        return NotificationService(session, self.queue, self.realtime, clock=lambda: now)


@pytest.fixture
def env(factory: Factory) -> Env:
    return Env(factory, MemoryJobQueue(clock=lambda: NOON), MemoryRealtime())


# ------------------------------------------------------------------ AC 1: hanya milik sendiri
async def test_user_sees_only_own_notifications_across_users_and_tenants(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    other = await build_world(admin_engine)
    u1, _ = await _member(admin_engine, world.tenant_id)
    u2, _ = await _member(admin_engine, world.tenant_id)
    u3, _ = await _member(admin_engine, other.tenant_id)

    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session)
        result = await svc.notify(EVENT, [u1, u2], PAYLOAD)
        assert set(result.in_app) == {u1, u2}
        await session.commit()
    async with app_session(env.factory, other.tenant_id) as session:
        await env.service(session).notify(EVENT, [u3], PAYLOAD)
        await session.commit()

    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session)
        rows1, _ = await svc.list_for_user(u1)
        rows2, _ = await svc.list_for_user(u2)
        assert [r.user_id for r in rows1] == [u1] and [r.user_id for r in rows2] == [u2]
        # User tenant lain tidak punya apa pun di tenant ini.
        assert (await svc.list_for_user(u3))[0] == []
        with pytest.raises(RecordNotFound):  # milik user lain di tenant sama
            await svc.mark_read(u1, rows2[0].id)
        assert await svc.unread_count(u2) == 1
    async with app_session(env.factory, other.tenant_id) as session:
        svc = env.service(session)
        with pytest.raises(RecordNotFound):  # lintas tenant
            await svc.mark_read(u3, rows1[0].id)
        assert [r.user_id for r in (await svc.list_for_user(u3))[0]] == [u3]


async def test_rls_hides_other_tenant_rows_even_without_user_filter(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    other = await build_world(admin_engine)
    u1, _ = await _member(admin_engine, world.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        await env.service(session).notify(EVENT, [u1], PAYLOAD)
        await session.commit()
    async with app_session(env.factory, other.tenant_id) as session:
        await session.connection()
        assert await session.scalar(text("SELECT count(*) FROM notifications")) == 0
    async with env.factory() as session:  # tanpa konteks tenant: fail-closed
        assert await session.scalar(text("SELECT count(*) FROM notifications")) == 0


async def test_non_member_recipient_is_skipped(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    member, _ = await _member(admin_engine, world.tenant_id)
    outsider, _ = await _member(admin_engine, (await build_world(admin_engine)).tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        result = await env.service(session).notify(EVENT, [member, outsider], PAYLOAD)
        assert result.skipped == (outsider,) and result.in_app == (member,)
        await session.commit()
    assert len(env.queue.jobs) == 1  # email hanya untuk member


async def test_unknown_event_type_is_denied(env: Env, world: World) -> None:
    async with app_session(env.factory, world.tenant_id) as session:
        with pytest.raises(UnknownEventType):
            await env.service(session).notify("tidak.terdaftar", [uuid7()], {})


async def test_notify_publishes_realtime_event_per_user(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    u1, _ = await _member(admin_engine, world.tenant_id)
    u2, _ = await _member(admin_engine, world.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        await env.service(session).notify(EVENT, [u1], PAYLOAD)
        await session.commit()
        events, cursor = await env.realtime.poll(user_channel(u1), 0)
        assert [e["type"] for e in events] == ["notification.created"] and cursor == 1
        assert (await env.realtime.poll(user_channel(u2), 0))[0] == []
        assert user_channel(u1).startswith(f"t/{world.tenant_id}/")


# ------------------------------------------------------------------ AC 2: preferensi email
async def test_email_preference_off_creates_no_job_and_no_email(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    u1, _ = await _member(admin_engine, world.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session)
        await svc.set_preferences(u1, [PreferenceView(EVENT, in_app=True, email=False)])
        result = await svc.notify(EVENT, [u1], PAYLOAD)
        await session.commit()
        assert result.in_app == (u1,) and result.email == ()
    assert env.queue.jobs == {}


async def test_in_app_preference_off_creates_no_row_but_email_still_queued(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    u1, _ = await _member(admin_engine, world.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session)
        await svc.set_preferences(u1, [PreferenceView(EVENT, in_app=False, email=True)])
        result = await svc.notify(EVENT, [u1], PAYLOAD)
        await session.commit()
        assert result.in_app == () and result.email == (u1,)
        assert (await svc.list_for_user(u1))[0] == []
    assert [j.name for j in env.queue.jobs.values()] == [EMAIL_JOB]


async def _run_email_job(env: Env, tenant_id: UUID, mailer: MemoryMailer) -> int:
    """Jalankan semua job email dengan handler asli, lalu kirim outbox (Mailer memori)."""
    ntf_jobs.get_notification_sessions = lambda: env.factory  # type: ignore[assignment]
    for job in list(env.queue.jobs.values()):
        with tenant_context(tenant_id):
            await ntf_jobs.send_notification_email(dict(job.payload))
    result = await OutboxDispatcher(env.factory, mailer, get_settings()).dispatch()
    return result.sent


@pytest.fixture(autouse=True)
def _restore_sessions_factory() -> Any:
    original = ntf_jobs.get_notification_sessions
    yield
    ntf_jobs.get_notification_sessions = original


async def test_email_job_sends_through_outbox_and_mailer(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    u1, email = await _member(admin_engine, world.tenant_id)
    async with admin_engine.begin() as conn:  # bersihkan sisa antrean test lain
        await conn.execute(
            text(
                "UPDATE email_outbox SET status='dead', params='{}'::jsonb "
                "WHERE status IN ('pending', 'sending')"
            )
        )
    async with app_session(env.factory, world.tenant_id) as session:
        await env.service(session).notify(EVENT, [u1], PAYLOAD, link="/inbox")
        await session.commit()
    mailer = MemoryMailer()
    assert await _run_email_job(env, world.tenant_id, mailer) == 1
    (message,) = mailer.sent
    assert message.to == (email,) and "Pengumuman" in message.subject
    assert "Isi pengumuman" in message.text and message.text.endswith("/inbox")


async def test_email_preference_turned_off_before_job_runs_sends_nothing(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    u1, _ = await _member(admin_engine, world.tenant_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE email_outbox SET status='dead', params='{}'::jsonb "
                "WHERE status IN ('pending', 'sending')"
            )
        )
    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session)
        await svc.notify(EVENT, [u1], PAYLOAD)
        await svc.set_preferences(u1, [PreferenceView(EVENT, in_app=True, email=False)])
        await session.commit()
    mailer = MemoryMailer()
    assert await _run_email_job(env, world.tenant_id, mailer) == 0
    assert mailer.sent == []


async def _set_proven(admin: AsyncEngine, user_id: UUID, proven: bool) -> None:
    async with admin.begin() as conn:
        await conn.execute(
            text("UPDATE users SET email_verified_at = :at WHERE id = :u"),
            {"at": NOON if proven else None, "u": user_id},
        )


async def test_unproven_address_gets_in_app_notifications_but_no_email(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    """Akun dari tautan undangan salinan: alamatnya mungkin milik orang lain (#372)."""
    u1, email = await _member(admin_engine, world.tenant_id)
    await _set_proven(admin_engine, u1, False)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE email_outbox SET status='dead', params='{}'::jsonb "
                "WHERE status IN ('pending', 'sending')"
            )
        )
    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session)
        assert (await svc.notify(EVENT, [u1], PAYLOAD)).in_app == (u1,)
        assert len((await svc.list_for_user(u1))[0]) == 1
        await session.commit()
    mailer = MemoryMailer()
    assert await _run_email_job(env, world.tenant_id, mailer) == 0
    async with admin_engine.connect() as conn:  # alamatnya juga tidak masuk antrean kirim
        queued = text("SELECT count(*) FROM email_outbox WHERE recipient = :e")
        assert await conn.scalar(queued, {"e": email}) == 0

    await _set_proven(admin_engine, u1, True)  # terbukti sebelum job (mis. jam tenang) berjalan
    assert await _run_email_job(env, world.tenant_id, mailer) == 1
    assert mailer.sent[0].to == (email,)


async def test_customer_text_in_an_email_cannot_become_a_link(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    u1, _ = await _member(admin_engine, world.tenant_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE email_outbox SET status='dead', params='{}'::jsonb "
                "WHERE status IN ('pending', 'sending')"
            )
        )
    payload = {
        "actor_name": "Tim www.evil.example",
        "document_label": "https://evil.example/x",
        "document_type": "contacts.contact",
    }
    async with app_session(env.factory, world.tenant_id) as session:
        await env.service(session).notify("approval.requested", [u1], payload)
        await session.commit()
    mailer = MemoryMailer()
    assert await _run_email_job(env, world.tenant_id, mailer) == 1
    assert mailer.sent[0].text == (
        "Tim www. evil. example mengajukan https evil. example/x (Kontak) untuk Anda setujui."
    )


# ------------------------------------------------------------------ batas email harian (#397)
APPROVAL = "approval.requested"  # dipicu tindakan pengguna, default: in_app + email


async def _on_trial(admin: AsyncEngine, *tenant_ids: UUID) -> None:
    async with admin.begin() as conn:
        await conn.execute(text("DELETE FROM auth_throttles"))
        await conn.execute(
            text(
                "UPDATE tenant_plans SET plan_code = 'trial', status = 'trial', "
                "trial_ends_at = now() + interval '30 days' WHERE tenant_id = ANY(:t)"
            ),
            {"t": list(tenant_ids)},
        )


async def _emails(
    env: Env, admin: AsyncEngine, tenant_id: UUID, member: tuple[UUID, str], event: str, times: int
) -> int:
    """Terbitkan `times` notifikasi, jalankan jobnya, lalu hitung email baru di antrean kirim."""
    user_id, email = member
    count = text("SELECT count(*) FROM email_outbox WHERE recipient = :e")
    async with admin.connect() as conn:
        before = await conn.scalar(count, {"e": email})
    env.queue.jobs.clear()
    async with app_session(env.factory, tenant_id) as session:
        for _ in range(times):
            await env.service(session).notify(event, [user_id], PAYLOAD)
        await session.commit()
    ntf_jobs.get_notification_sessions = lambda: env.factory  # type: ignore[assignment]
    for job in list(env.queue.jobs.values()):
        with tenant_context(tenant_id):
            await ntf_jobs.send_notification_email(dict(job.payload))
    async with admin.connect() as conn:
        return int(await conn.scalar(count, {"e": email}) or 0) - int(before or 0)


async def _in_app(env: Env, tenant_id: UUID, user_id: UUID) -> int:
    async with app_session(env.factory, tenant_id) as session:
        return await env.service(session).unread_count(user_id)


async def test_trial_tenant_cannot_use_up_the_email_quota(
    env: Env, world: World, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Emailnya berhenti di batas tenant; notifikasinya tetap ada di aplikasi, dan pengingat dari
    platform tetap dikirim."""
    member = await _member(admin_engine, world.tenant_id)
    await _on_trial(admin_engine, world.tenant_id)
    monkeypatch.setattr(ntf_jobs, "EMAIL_PER_TRIAL", (2, ntf_jobs.DAY))
    assert await _emails(env, admin_engine, world.tenant_id, member, APPROVAL, 4) == 2
    assert await _in_app(env, world.tenant_id, member[0]) == 4
    assert await _emails(env, admin_engine, world.tenant_id, member, "plan.trial_ending", 1) == 1

    # Hanya memilih email: di atas batas, notifikasinya dipindah ke aplikasi, bukan hilang.
    other = await _member(admin_engine, world.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        only_email = PreferenceView(APPROVAL, in_app=False, email=True)
        await env.service(session).set_preferences(other[0], [only_email])
        await session.commit()
    assert await _emails(env, admin_engine, world.tenant_id, other, APPROVAL, 1) == 0
    async with app_session(env.factory, world.tenant_id) as session:
        (row,) = (await env.service(session).list_for_user(other[0]))[0]
    assert (row.event_type, row.payload) == (APPROVAL, PAYLOAD)


async def test_all_trial_tenants_share_one_notification_email_limit(
    env: Env, world: World, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Satu orang bisa membuat beberapa tenant Trial. Paket berbayar hanya dibatasi per penerima,
    dan jatah penerima itu tidak dimakan email yang ditolak di tenant Trial."""
    second, paid = await build_world(admin_engine), await build_world(admin_engine)
    await _on_trial(admin_engine, world.tenant_id, second.tenant_id)
    settings = get_settings().model_copy(update={"trial_notification_emails_per_day": 3})
    monkeypatch.setattr(ntf_jobs, "get_settings", lambda: settings)
    monkeypatch.setattr(ntf_jobs, "EMAIL_PER_RECIPIENT", (5, ntf_jobs.DAY))
    monkeypatch.setattr(ntf_jobs, "EMAIL_PER_TRIAL", (2, ntf_jobs.DAY))
    first, both = [await _member(admin_engine, t) for t in (world.tenant_id, second.tenant_id)]
    async with app_session(env.factory, paid.tenant_id) as session:
        await iam_services.create_membership(session, user_id=both[0], scope_all=True)
        await session.commit()

    assert await _emails(env, admin_engine, world.tenant_id, first, APPROVAL, 2) == 2
    assert await _emails(env, admin_engine, second.tenant_id, both, APPROVAL, 9) == 1
    # Dua jatah penerima terpakai: satu terkirim, satu ditolak batas bersama. Tujuh tidak dihitung.
    assert await _emails(env, admin_engine, paid.tenant_id, both, APPROVAL, 9) == 3


# ------------------------------------------------------------------ AC 3: jam tenang
async def test_event_in_quiet_hours_is_delayed_to_end_of_quiet_hours(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    u1, _ = await _member(admin_engine, world.tenant_id)
    u2, _ = await _member(admin_engine, world.tenant_id)  # tanpa jam tenang
    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session, NIGHT)
        await svc.set_quiet_hours(u1, QuietHours(time(22), time(7), "Asia/Jakarta"))
        result = await svc.notify(EVENT, [u1, u2], PAYLOAD)
        await session.commit()
        assert result.delayed == (u1,) and set(result.email) == {u1, u2}
        assert len(result.in_app) == 2  # in-app tetap langsung
    by_user = {j.payload["user_id"]: j for j in env.queue.jobs.values()}
    assert by_user[str(u1)].run_at == NIGHT_END
    assert by_user[str(u2)].run_at == NOON  # MemoryJobQueue memakai clock-nya sendiri bila None
    # Job u1 belum jatuh tempo pada NIGHT (queue clock NOON < NIGHT_END) -> tidak dijalankan.
    assert (
        env.queue.jobs[next(k for k, j in env.queue.jobs.items() if j is by_user[str(u1)])].status
        == "pending"
    )


async def test_event_outside_quiet_hours_is_not_delayed(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    u1, _ = await _member(admin_engine, world.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session, NOON)
        await svc.set_quiet_hours(u1, QuietHours(time(22), time(7), "Asia/Jakarta"))
        result = await svc.notify(EVENT, [u1], PAYLOAD)
        await session.commit()
        assert result.delayed == ()


async def test_quiet_hours_respect_user_timezone(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    u1, _ = await _member(admin_engine, world.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session, NIGHT)  # 16:00 UTC = 17:00 London? (UTC+0): di luar 22-07
        await svc.set_quiet_hours(u1, QuietHours(time(22), time(7), "Europe/London"))
        assert (await svc.notify(EVENT, [u1], PAYLOAD)).delayed == ()
        await svc.set_quiet_hours(u1, QuietHours(time(15), time(18), "Europe/London"))
        result = await svc.notify(EVENT, [u1], PAYLOAD)
        assert result.delayed == (u1,)
        await session.commit()


# ------------------------------------------------------------------ API
@pytest.fixture
async def api(factory: Factory, env: Env) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    application = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    application.dependency_overrides[get_session] = _session
    application.dependency_overrides[get_mailer] = lambda: MemoryMailer()
    application.dependency_overrides[get_job_queue] = lambda: env.queue
    application.dependency_overrides[get_realtime] = lambda: env.realtime
    application.dependency_overrides[get_access_token_codec] = lambda: AccessTokenCodec(
        "t" * 48, 900
    )
    ip = f"10.9.{uuid7().int % 250}.{uuid7().int % 250 + 1}"
    async with _client(application, ip) as client:
        yield application, client


async def _auth(
    api: tuple[Any, httpx.AsyncClient], user_id: UUID, email: str, tenant_id: UUID
) -> dict[str, str]:
    application, client = api
    return await tenant_headers(application, client, user_id, email, tenant_id)


async def test_api_only_returns_and_mutates_own_notifications(
    api: tuple[Any, httpx.AsyncClient], env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    _, client = api
    other = await build_world(admin_engine)
    u1, e1 = await _member(admin_engine, world.tenant_id)
    u2, e2 = await _member(admin_engine, world.tenant_id)
    u3, e3 = await _member(admin_engine, other.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        await env.service(session).notify(EVENT, [u1, u2], PAYLOAD)
        await session.commit()
    h1, h2, h3 = (
        await _auth(api, u1, e1, world.tenant_id),
        await _auth(api, u2, e2, world.tenant_id),
        await _auth(api, u3, e3, other.tenant_id),
    )
    page1 = (await client.get("/api/v1/notifications", headers=h1)).json()
    page2 = (await client.get("/api/v1/notifications", headers=h2)).json()
    assert len(page1["items"]) == 1 and len(page2["items"]) == 1
    assert page1["items"][0]["id"] != page2["items"][0]["id"]
    assert page1["items"][0]["title"] == "Pengumuman"
    assert (await client.get("/api/v1/notifications", headers=h3)).json()["items"] == []
    target = page2["items"][0]["id"]
    for headers in (h1, h3):  # user lain di tenant sama, dan user tenant lain
        response = await client.post(f"/api/v1/notifications/{target}/read", headers=headers)
        assert response.status_code == 404
    assert (await client.get("/api/v1/notifications/unread-count", headers=h2)).json() == {
        "count": 1
    }
    assert (
        await client.post(f"/api/v1/notifications/{target}/read", headers=h2)
    ).status_code == 200
    assert (await client.get("/api/v1/notifications/unread-count", headers=h2)).json() == {
        "count": 0
    }
    assert (await client.get("/api/v1/notifications/unread-count", headers=h1)).json() == {
        "count": 1
    }


async def test_api_cursor_pagination_unread_filter_and_read_all(
    api: tuple[Any, httpx.AsyncClient], env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    _, client = api
    u1, e1 = await _member(admin_engine, world.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        svc = env.service(session)
        for i in range(5):
            await svc.notify(EVENT, [u1], {"title": f"n{i}", "message": ""})
        await session.commit()
    headers = await _auth(api, u1, e1, world.tenant_id)
    first = (await client.get("/api/v1/notifications?limit=2", headers=headers)).json()
    assert [i["title"] for i in first["items"]] == ["n4", "n3"] and first["next_cursor"]
    second = (
        await client.get(
            f"/api/v1/notifications?limit=2&cursor={first['next_cursor']}", headers=headers
        )
    ).json()
    assert [i["title"] for i in second["items"]] == ["n2", "n1"]
    last = (
        await client.get(
            f"/api/v1/notifications?limit=2&cursor={second['next_cursor']}", headers=headers
        )
    ).json()
    assert [i["title"] for i in last["items"]] == ["n0"] and last["next_cursor"] is None
    await client.post(f"/api/v1/notifications/{first['items'][0]['id']}/read", headers=headers)
    unread = (await client.get("/api/v1/notifications?unread_only=true", headers=headers)).json()
    assert len(unread["items"]) == 4
    assert (await client.post("/api/v1/notifications/read-all", headers=headers)).json() == {
        "updated": 4
    }
    assert (await client.get("/api/v1/notifications/unread-count", headers=headers)).json() == {
        "count": 0
    }
    assert (await client.get("/api/v1/notifications?limit=0", headers=headers)).status_code == 422


async def test_api_preferences_and_quiet_hours_roundtrip(
    api: tuple[Any, httpx.AsyncClient], env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    _, client = api
    u1, e1 = await _member(admin_engine, world.tenant_id)
    u2, e2 = await _member(admin_engine, world.tenant_id)
    h1, h2 = await _auth(api, u1, e1, world.tenant_id), await _auth(api, u2, e2, world.tenant_id)
    before = (await client.get("/api/v1/notifications/preferences", headers=h1)).json()
    assert before["email_verified"] is True
    prefs = before["items"]
    pick = next(p for p in prefs if p["event_type"] == EVENT)
    assert pick["email"] is True
    body = {"items": [{"event_type": EVENT, "in_app": True, "email": False}]}
    assert (
        await client.put("/api/v1/notifications/preferences", json=body, headers=h1)
    ).status_code == 200
    again = (await client.get("/api/v1/notifications/preferences", headers=h1)).json()["items"]
    other = (await client.get("/api/v1/notifications/preferences", headers=h2)).json()["items"]
    again_pick = next(p for p in again if p["event_type"] == EVENT)
    other_pick = next(p for p in other if p["event_type"] == EVENT)
    assert again_pick["email"] is False and other_pick["email"] is True  # per user
    bad = {"items": [{"event_type": "tidak.ada", "in_app": True, "email": True}]}
    assert (
        await client.put("/api/v1/notifications/preferences", json=bad, headers=h1)
    ).status_code == 422

    assert (await client.get("/api/v1/notifications/quiet-hours", headers=h1)).json() == {
        "start": None, "end": None, "timezone": "Asia/Jakarta",
    }  # fmt: skip
    quiet = {"start": "22:00", "end": "07:00", "timezone": "Asia/Makassar"}
    saved = await client.put("/api/v1/notifications/quiet-hours", json=quiet, headers=h1)
    assert saved.status_code == 200 and saved.json()["timezone"] == "Asia/Makassar"
    assert (await client.get("/api/v1/notifications/quiet-hours", headers=h1)).json()[
        "start"
    ] == "22:00:00"
    assert (await client.get("/api/v1/notifications/quiet-hours", headers=h2)).json()[
        "start"
    ] is None
    cleared = await client.put(
        "/api/v1/notifications/quiet-hours", json={"timezone": "Asia/Makassar"}, headers=h1
    )
    assert cleared.json()["start"] is None
    half = await client.put(
        "/api/v1/notifications/quiet-hours", json={"start": "22:00"}, headers=h1
    )
    assert half.status_code == 422


async def test_first_saves_at_the_same_time_do_not_collide(
    env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    """Dua tab menyimpan untuk pertama kalinya (#383): yang kedua menunggu, lalu mengubah."""
    u1, _ = await _member(admin_engine, world.tenant_id)
    first_wrote = asyncio.Event()

    async def save(email: bool, *, first: bool) -> None:
        async with app_session(env.factory, world.tenant_id) as session:
            svc = env.service(session)
            if not first:
                await first_wrote.wait()
            await svc.set_quiet_hours(u1, QuietHours(time(22), time(7), "Asia/Jakarta"))
            await svc.set_preferences(u1, [PreferenceView(EVENT, in_app=True, email=email)])
            if first:
                first_wrote.set()
                await asyncio.sleep(0.3)  # beri waktu simpanan kedua untuk sampai di kunci
            await session.commit()

    await asyncio.gather(save(True, first=True), save(False, first=False))
    async with app_session(env.factory, world.tenant_id) as session:
        saved = await env.service(session).get_preferences(u1)
        assert next(p.email for p in saved if p.event_type == EVENT) is False


async def test_api_changing_settings_is_rate_limited_per_user(
    api: tuple[Any, httpx.AsyncClient],
    world: World,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ntf_controllers, "CHANGES_PER_USER", (2, 3600))
    _, client = api
    u1, e1 = await _member(admin_engine, world.tenant_id)
    u2, e2 = await _member(admin_engine, world.tenant_id)
    h1, h2 = await _auth(api, u1, e1, world.tenant_id), await _auth(api, u2, e2, world.tenant_id)
    prefs = {"items": [{"event_type": EVENT, "in_app": True, "email": False}]}
    quiet = {"start": "22:00", "end": "07:00", "timezone": "Asia/Jakarta"}

    async def save(headers: dict[str, str], path: str, body: dict[str, Any]) -> int:
        url = f"/api/v1/notifications/{path}"
        return (await client.put(url, json=body, headers=headers)).status_code

    assert await save(h1, "preferences", prefs) == 200
    assert await save(h1, "quiet-hours", quiet) == 200
    assert await save(h1, "preferences", prefs) == 429
    assert await save(h1, "quiet-hours", quiet) == 429
    assert await save(h2, "preferences", prefs) == 200  # dihitung per pengguna
    assert (await client.get("/api/v1/notifications/preferences", headers=h1)).status_code == 200


async def test_every_member_manages_only_their_own_notifications_without_a_permission(
    api: tuple[Any, httpx.AsyncClient], env: Env, world: World, admin_engine: AsyncEngine
) -> None:
    """Keputusan PO (#377): cukup keanggotaan aktif; notifikasi anggota lain tetap 404."""
    _, client = api
    u1, e1 = await _member(admin_engine, world.tenant_id)
    u2, e2 = await _member(admin_engine, world.tenant_id)
    async with app_session(env.factory, world.tenant_id) as session:
        await env.service(session).notify(EVENT, [u1], PAYLOAD)
        await session.commit()
    h1, h2 = await _auth(api, u1, e1, world.tenant_id), await _auth(api, u2, e2, world.tenant_id)
    url = "/api/v1/notifications"
    items = (await client.get(url, headers=h1)).json()["items"]
    assert [i["title"] for i in items] == [PAYLOAD["title"]]
    assert (await client.get(url, headers=h2)).json()["items"] == []
    read = f"{url}/{items[0]['id']}/read"
    assert (await client.post(read, headers=h2)).status_code == 404
    assert (await client.post(f"{url}/read-all", headers=h2)).json() == {"updated": 0}
    assert (await client.get(f"{url}/unread-count", headers=h1)).json() == {"count": 1}
    assert (await client.post(read, headers=h1)).status_code == 200
    assert (await client.get(url)).status_code == 401
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE iam_memberships SET status = 'inactive' WHERE user_id = :u"), {"u": u1}
        )
    assert (await client.get(url, headers=h1)).status_code == 403
