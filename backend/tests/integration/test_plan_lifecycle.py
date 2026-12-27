"""Siklus hidup paket (ADR 0020 §7): trial → read_only → archived + pengingat (PostgreSQL)."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.adapters.pg_jobs import PostgresJobQueue
from app.core.adapters.realtime import MemoryRealtime
from app.core.tenancy.context import tenant_context
from app.modules.notifications.service import EMAIL_JOB
from app.modules.plans import admin, jobs, lifecycle
from app.modules.plans.permissions import PLAN_VIEW
from tests.integration.iam_helpers import World, add_member, build_world
from tests.integration.test_auth import auth_tables  # noqa: F401
from tests.integration.test_iam import iam_tables  # noqa: F401
from tests.integration.test_org import org_tables  # noqa: F401

Factory = async_sessionmaker[AsyncSession]
NOW = datetime.now(UTC).replace(microsecond=0)
DAY = timedelta(days=1)


@pytest.fixture
def owner(admin_engine: AsyncEngine, iam_tables: None) -> Factory:  # noqa: F811
    """Koneksi owner/platform, seperti `scripts/plan.py`."""
    return async_sessionmaker(admin_engine, expire_on_commit=False)


@pytest.fixture
async def world(admin_engine: AsyncEngine, owner: Factory) -> World:
    return await build_world(admin_engine)


@pytest.fixture(autouse=True)
async def only_this_test(admin_engine: AsyncEngine, iam_tables: None) -> AsyncIterator[None]:  # noqa: F811
    """Job memindai semua tenant: sisihkan baris milik test lain dari jendela waktu uji."""
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE tenant_plans SET status = 'active' "
                "WHERE status = 'trial' OR (status = 'read_only' AND plan_code = 'trial')"
            )
        )
    yield


async def _set(
    engine: AsyncEngine,
    tid: UUID,
    *,
    plan: str = "trial",
    status: str = "trial",
    ends: datetime | None = None,
    changed: datetime = NOW,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE tenant_plans SET plan_code = :p, status = :s, trial_ends_at = :e, "
                "status_changed_at = :c, overrides = '{}'::jsonb WHERE tenant_id = :t"
            ),
            {"p": plan, "s": status, "e": ends, "c": changed, "t": tid},
        )


async def _rows(engine: AsyncEngine, sql: str, tid: UUID) -> list[Any]:
    async with engine.connect() as conn:
        return list((await conn.execute(text(sql), {"t": tid})).mappings())


async def _plan(engine: AsyncEngine, tid: UUID) -> Any:
    return (await _rows(engine, "SELECT * FROM tenant_plans WHERE tenant_id = :t", tid))[0]


async def _audits(engine: AsyncEngine, tid: UUID) -> list[Any]:
    sql = "SELECT * FROM audit_log WHERE tenant_id = :t AND action = 'plan_change'"
    return await _rows(engine, sql, tid)


async def _reminders(engine: AsyncEngine, tid: UUID) -> list[Any]:
    rows = await _rows(engine, "SELECT * FROM jobs WHERE tenant_id = :t", tid)
    return [r for r in rows if r["name"] == lifecycle.REMINDER_JOB]


async def _run(owner: Factory, *, apply: bool = True, now: datetime = NOW) -> Any:
    return await lifecycle.run_lifecycle(owner, PostgresJobQueue(owner), apply=apply, now=now)


async def test_expired_trial_becomes_read_only_once_and_is_audited(
    owner: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    await _set(admin_engine, tid, ends=NOW - DAY)
    dry = await _run(owner, apply=False)
    assert [c.tenant.id for c in dry.changes] == [tid] and not dry.changes[0].applied
    assert (await _plan(admin_engine, tid))["status"] == "trial"

    results = await asyncio.gather(_run(owner), _run(owner))  # dua run paralel: satu perubahan
    assert sum(len([c for c in r.changes if c.applied]) for r in results) == 1
    assert not any(r.failed for r in results)
    plan = await _plan(admin_engine, tid)
    assert plan["status"] == "read_only" and plan["purge_after"] is None
    assert plan["status_changed_at"] > NOW - DAY
    [audit] = await _audits(admin_engine, tid)
    assert "platform:lifecycle" in str(dict(audit))
    assert (await _run(owner)).changes == []


async def test_archive_waits_thirty_days_after_read_only_and_never_schedules_purge(
    owner: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    ends = NOW - 90 * DAY  # tenggat trial lama tidak memperpendek masa baca-saja
    await _set(
        admin_engine,
        tid,
        status="read_only",
        ends=ends,
        changed=NOW - 30 * DAY + timedelta(hours=1),
    )
    assert (await _run(owner)).changes == []
    assert [c.tenant.id for c in (await _run(owner, now=NOW + DAY)).changes] == [tid]
    plan = await _plan(admin_engine, tid)
    assert plan["status"] == "archived" and plan["purge_after"] is None
    assert (await _run(owner, now=NOW + 400 * DAY)).changes == []


@pytest.mark.parametrize(
    ("plan", "status"),
    [("business", "read_only"), ("starter", "active"), ("trial", "archived")],
)
async def test_other_plans_and_statuses_are_left_alone(
    owner: Factory, world: World, admin_engine: AsyncEngine, plan: str, status: str
) -> None:
    await _set(
        admin_engine,
        world.tenant_id,
        plan=plan,
        status=status,
        ends=NOW - 90 * DAY,
        changed=NOW - 90 * DAY,
    )
    result = await _run(owner)
    assert result.changes == [] and result.reminders == []
    assert (await _plan(admin_engine, world.tenant_id))["status"] == status


async def test_upgrade_between_selection_and_write_wins(
    owner: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    await _set(admin_engine, tid, ends=NOW - DAY)
    stale = (await _plan(admin_engine, tid))["version"]
    await admin.assign(
        owner,
        str(tid),
        operator="ani",
        plan_code="business",
        status="active",
        trial_ends_at=None,
        apply=True,
    )
    plan = await _plan(admin_engine, tid)
    for version in (stale, plan["version"]):  # versi usang, dan SQL manual tanpa menaikkan versi
        change = await admin.advance(
            owner,
            tid,
            operator="lifecycle",
            next_status=partial(lifecycle._next_status, now=NOW),
            expected_version=version,
            apply=True,
        )
        assert not change.changed
    assert (plan["plan_code"], plan["status"]) == ("business", "active")


async def test_moving_a_long_read_only_tenant_to_trial_restarts_the_archive_clock(
    owner: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    old = NOW - 60 * DAY
    await _set(admin_engine, tid, plan="business", status="read_only", ends=old, changed=old)
    await admin.assign(
        owner, str(tid), operator="ani", plan_code="trial", status="read_only", apply=True
    )
    assert (await _run(owner)).changes == []


async def test_a_slug_that_looks_like_another_tenant_id_does_not_block_the_run(
    owner: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    other = await build_world(admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tenants SET slug = :s WHERE id = :t"),
            {"s": str(world.tenant_id), "t": other.tenant_id},
        )
    await _set(admin_engine, world.tenant_id, ends=NOW - DAY)
    result = await _run(owner)
    assert [c.tenant.id for c in result.changes] == [world.tenant_id] and not result.failed


async def test_one_failing_tenant_does_not_stop_the_others(
    owner: Factory, world: World, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = await build_world(admin_engine)
    for tid in (world.tenant_id, other.tenant_id):
        await _set(admin_engine, tid, ends=NOW - DAY)
    original = lifecycle.advance

    async def flaky(factory: Factory, tenant_id: UUID, **kwargs: Any) -> admin.Change:
        if tenant_id == world.tenant_id:
            raise RuntimeError("boom")
        return await original(factory, tenant_id, **kwargs)

    monkeypatch.setattr(lifecycle, "advance", flaky)
    result = await _run(owner)
    assert result.failed == [world.tenant_id]
    assert [c.tenant.id for c in result.changes] == [other.tenant_id]


async def test_reminders_are_queued_once_per_threshold_and_deadline(
    owner: Factory, world: World, admin_engine: AsyncEngine
) -> None:
    tid = world.tenant_id
    ends = NOW + 3 * DAY
    await _set(admin_engine, tid, ends=ends + timedelta(minutes=1))
    assert (await _run(owner)).reminders == []  # belum H-3
    await _set(admin_engine, tid, ends=ends)
    assert (await _run(owner, apply=False)).reminders == [(tid, 3)]
    assert await _reminders(admin_engine, tid) == []  # dry run

    await asyncio.gather(_run(owner), _run(owner))
    assert len(await _reminders(admin_engine, tid)) == 1
    assert (await _run(owner, now=NOW + 2 * DAY)).reminders == [(tid, 1)]
    await _run(owner, now=NOW + 2 * DAY)
    assert len(await _reminders(admin_engine, tid)) == 2
    await _set(admin_engine, tid, ends=ends + DAY)  # diperpanjang → tenggat baru
    await _run(owner, now=NOW + 2 * DAY)
    assert len(await _reminders(admin_engine, tid)) == 3


class Reminder:
    """Menjalankan handler pengingat dengan role aplikasi (RLS aktif)."""

    def __init__(self, engine: AsyncEngine, tenant_id: UUID) -> None:
        self.engine, self.tenant_id = engine, tenant_id

    async def send(self, ends: datetime, day: int = 3) -> list[Any]:
        with tenant_context(self.tenant_id):
            await jobs.send_trial_reminder({"trial_ends_at": ends.isoformat(), "day": day})
        return await self.sent()

    async def sent(self) -> list[Any]:
        sql = "SELECT * FROM notifications WHERE tenant_id = :t"
        rows = await _rows(self.engine, sql, self.tenant_id)
        return [r for r in rows if r["event_type"] == jobs.TRIAL_ENDING]

    async def emails(self) -> list[str]:
        rows = await _rows(self.engine, "SELECT * FROM jobs WHERE tenant_id = :t", self.tenant_id)
        return sorted(r["payload"]["user_id"] for r in rows if r["name"] == EMAIL_JOB)


@pytest.fixture
def reminder(
    world: World,
    admin_engine: AsyncEngine,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> Reminder:
    monkeypatch.setattr(jobs, "get_plan_sessions", lambda: session_factory)
    monkeypatch.setattr(jobs, "get_job_queue", lambda: PostgresJobQueue(session_factory))
    monkeypatch.setattr(jobs, "get_realtime", MemoryRealtime)
    return Reminder(admin_engine, world.tenant_id)


async def test_reminder_reaches_only_members_who_can_open_the_plan_page(
    world: World, admin_engine: AsyncEngine, reminder: Reminder
) -> None:
    tid = world.tenant_id
    viewer, *_ = await add_member(admin_engine, tid, permissions=[PLAN_VIEW], scope_all=True)
    await add_member(admin_engine, tid, permissions=["core.company.view"], scope_all=True)
    await add_member(admin_engine, tid, permissions=[PLAN_VIEW], scope_all=True, status="inactive")
    ends = NOW + 3 * DAY
    await _set(admin_engine, tid, ends=ends)

    assert await reminder.send(ends - DAY) == []  # tenggat lama (trial diperpanjang) → basi
    rows = await reminder.send(ends)
    assert {r["user_id"] for r in rows} == {world.owner_id, viewer}
    assert {(r["payload"]["days"], r["link"]) for r in rows} == {(3, jobs.PLAN_ROUTE)}

    await _set(admin_engine, tid, plan="business", status="active", ends=ends)
    assert len(await reminder.send(ends)) == 2  # sudah upgrade → tidak ada pengingat baru


async def test_late_worker_sends_only_the_reminder_that_still_applies(
    world: World, admin_engine: AsyncEngine, reminder: Reminder
) -> None:
    ends = NOW + timedelta(hours=20)
    await _set(admin_engine, world.tenant_id, ends=ends)
    assert await reminder.send(ends, day=3) == []
    assert [r["payload"]["days"] for r in await reminder.send(ends, day=1)] == [1]


async def test_suspended_tenant_gets_no_reminder(
    world: World, admin_engine: AsyncEngine, reminder: Reminder
) -> None:
    ends = NOW + 3 * DAY
    await _set(admin_engine, world.tenant_id, ends=ends)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tenants SET status = 'suspended' WHERE id = :t"), {"t": world.tenant_id}
        )
    assert await reminder.send(ends) == []


async def test_retry_after_a_partial_failure_does_not_email_anyone_twice(
    world: World,
    admin_engine: AsyncEngine,
    session_factory: Factory,
    reminder: Reminder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for _ in range(2):
        await add_member(admin_engine, world.tenant_id, permissions=[PLAN_VIEW], scope_all=True)
    ends = NOW + 3 * DAY
    await _set(admin_engine, world.tenant_id, ends=ends)

    class FailsOnThird(PostgresJobQueue):
        calls = 0

        async def enqueue(self, *args: Any, **kwargs: Any) -> str:
            type(self).calls += 1
            if type(self).calls == 3:
                raise ConnectionError("queue unavailable")
            return await super().enqueue(*args, **kwargs)

    monkeypatch.setattr(jobs, "get_job_queue", lambda: FailsOnThird(session_factory))
    with pytest.raises(ConnectionError):
        await reminder.send(ends)
    assert len(await reminder.emails()) == 2 and await reminder.sent() == []
    assert len(await reminder.send(ends)) == 3
    emails = await reminder.emails()
    assert len(emails) == len(set(emails)) == 3
