"""Siklus hidup paket (ADR 0020 §7): trial → read_only → archived + pengingat (PostgreSQL)."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.adapters.pg_jobs import PostgresJobQueue
from app.core.adapters.realtime import MemoryRealtime
from app.core.tenancy.context import tenant_context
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
    change = await admin.advance(
        owner, tid, operator="lifecycle", status="read_only", expected_version=stale, apply=True
    )
    assert not change.changed
    plan = await _plan(admin_engine, tid)
    assert (plan["plan_code"], plan["status"]) == ("business", "active")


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


async def test_reminder_reaches_only_members_who_can_open_the_plan_page(
    world: World,
    admin_engine: AsyncEngine,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid = world.tenant_id
    viewer, *_ = await add_member(admin_engine, tid, permissions=[PLAN_VIEW], scope_all=True)
    await add_member(admin_engine, tid, permissions=["core.company.view"], scope_all=True)
    await add_member(admin_engine, tid, permissions=[PLAN_VIEW], scope_all=True, status="inactive")
    ends = NOW + 3 * DAY
    await _set(admin_engine, tid, ends=ends)
    monkeypatch.setattr(jobs, "get_plan_sessions", lambda: session_factory)
    monkeypatch.setattr(jobs, "get_job_queue", lambda: PostgresJobQueue(session_factory))
    monkeypatch.setattr(jobs, "get_realtime", MemoryRealtime)
    sql = "SELECT * FROM notifications WHERE tenant_id = :t"

    async def send(deadline: datetime) -> list[Any]:
        with tenant_context(tid):
            await jobs.send_trial_reminder({"trial_ends_at": deadline.isoformat()})
        rows = await _rows(admin_engine, sql, tid)
        return [r for r in rows if r["event_type"] == jobs.TRIAL_ENDING]

    assert await send(ends - DAY) == []  # tenggat lama (trial diperpanjang) → basi
    rows = await send(ends)
    assert {r["user_id"] for r in rows} == {world.owner_id, viewer}
    assert {(r["payload"]["days"], r["link"]) for r in rows} == {(3, jobs.PLAN_ROUTE)}

    await _set(admin_engine, tid, plan="business", status="active", ends=ends)
    assert len(await send(ends)) == 2  # sudah upgrade → tidak ada pengingat baru
