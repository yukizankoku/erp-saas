"""CLI platform `scripts/plan.py` + `app.modules.plans.admin` (PostgreSQL; ADR 0020 §3, §9).

Koneksi "platform" di sini = role NOSUPERUSER NOBYPASSRLS berhak tulis, sehingga INSERT `audit_log`
hanya lolos bila konteks tenant benar-benar terikat (FORCE RLS).
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.db import engine_options
from app.core.ids import uuid7
from app.modules.plans import admin
from tests.integration.conftest import APP_TEST_ROLE, BACKEND_DIR, audit_grants_sql

Factory = async_sessionmaker[AsyncSession]
PLATFORM_ROLE = "plan_platform_test"

_spec = spec_from_file_location("plan_cli", BACKEND_DIR.parent / "scripts" / "plan.py")
assert _spec is not None and _spec.loader is not None
cli = module_from_spec(_spec)
_spec.loader.exec_module(cli)


@pytest.fixture
async def platform(
    database_url: str, admin_engine: AsyncEngine, rls_tables: None
) -> AsyncIterator[Factory]:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = "
                f"'{PLATFORM_ROLE}') THEN CREATE ROLE {PLATFORM_ROLE} NOLOGIN NOSUPERUSER "
                f"NOBYPASSRLS; END IF; END $$"
            )
        )
        await conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {PLATFORM_ROLE}"))
        await conn.execute(text(f"GRANT SELECT ON tenants TO {PLATFORM_ROLE}"))
        await conn.execute(text(f"GRANT SELECT, INSERT, UPDATE ON tenant_plans TO {PLATFORM_ROLE}"))
        await conn.execute(text(audit_grants_sql(PLATFORM_ROLE)))
    engine = create_async_engine(database_url, **engine_options(0))

    @event.listens_for(engine.sync_engine, "connect")
    def _set_role(dbapi_connection: Any, connection_record: Any) -> None:
        dbapi_connection.run_async(lambda conn: conn.execute(f"SET ROLE {PLATFORM_ROLE}"))

    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _tenant(engine: AsyncEngine, **plan: Any) -> UUID:
    tid = uuid7()
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:id, 'T', :slug)"),
            {"id": tid, "slug": f"t-{tid.hex}"},
        )
        if plan:
            await conn.execute(
                text("INSERT INTO tenant_plans (tenant_id, plan_code, status) VALUES (:t, :c, :s)"),
                {"t": tid, "c": plan["plan"], "s": plan["status"]},
            )
    return tid


async def _rows(engine: AsyncEngine, sql: str, tid: UUID) -> list[Any]:
    async with engine.connect() as conn:
        return list((await conn.execute(text(sql), {"t": tid})).mappings())


async def _plan(engine: AsyncEngine, tid: UUID) -> Any:
    rows = await _rows(engine, "SELECT * FROM tenant_plans WHERE tenant_id = :t", tid)
    return rows[0] if rows else None


async def _audits(engine: AsyncEngine, tid: UUID) -> list[Any]:
    return await _rows(
        engine, "SELECT * FROM audit_log WHERE tenant_id = :t ORDER BY occurred_at, id", tid
    )


async def test_assign_existing_row_dry_run_apply_audit_and_noop(
    platform: Factory, admin_engine: AsyncEngine
) -> None:
    tid = await _tenant(admin_engine, plan="business", status="active")
    other = await _tenant(admin_engine, plan="business", status="active")
    first, untouched = await _plan(admin_engine, tid), await _plan(admin_engine, other)
    args: dict[str, Any] = {"operator": "budi", "plan_code": "starter", "status": "active"}

    dry = await admin.assign(platform, str(tid), **args)
    assert dry.changed and not dry.applied and dry.after.plan_code == "starter"
    assert await _plan(admin_engine, tid) == first and await _audits(admin_engine, tid) == []

    done = await admin.assign(platform, f"t-{tid.hex}", apply=True, **args)  # by slug
    assert done.applied and done.tenant_id == tid
    row = await _plan(admin_engine, tid)
    assert (row["plan_code"], row["version"], row["updated_by"]) == ("starter", 2, "platform:budi")
    assert row["updated_at"] > first["updated_at"]
    assert row["status_changed_at"] == first["status_changed_at"]  # status tetap
    [log] = await _audits(admin_engine, tid)
    assert (log["action"], log["entity_type"], log["entity_id"]) == (
        "plan_change",
        "tenant_plans",
        tid,
    )
    assert log["actor_user_id"] is None and log["details"] == {"actor": "platform:budi"}
    assert log["changes"] == {
        "plan_code": {"old": "business", "new": "starter"},
        "version": {"old": 1, "new": 2},
    }

    again = await admin.assign(platform, str(tid), apply=True, **args)
    assert not again.changed and not again.applied
    assert await _plan(admin_engine, tid) == row and len(await _audits(admin_engine, tid)) == 1

    await admin.assign(
        platform, str(tid), operator="budi", plan_code="starter", status="read_only", apply=True
    )
    assert (await _plan(admin_engine, tid))["status_changed_at"] > first["status_changed_at"]
    assert await _plan(admin_engine, other) == untouched
    assert await _audits(admin_engine, other) == []


async def test_assign_creates_row_and_purge_schedule_is_cleared_on_reactivation(
    platform: Factory, admin_engine: AsyncEngine
) -> None:
    tid = await _tenant(admin_engine)
    ends = datetime.now(UTC) + timedelta(days=7)
    args: dict[str, Any] = {"operator": "budi", "plan_code": "trial", "status": "trial"}
    with pytest.raises(admin.PlanAdminError, match="requires --trial-ends-at"):
        await admin.assign(platform, str(tid), apply=True, **args)
    dry = await admin.assign(platform, str(tid), trial_ends_at=ends, **args)
    assert dry.before is None and await _plan(admin_engine, tid) is None

    await admin.assign(platform, str(tid), trial_ends_at=ends, apply=True, **args)
    row = await _plan(admin_engine, tid)
    assert (row["status"], row["trial_ends_at"], row["version"]) == ("trial", ends, 1)
    assert (await admin.show(platform, str(tid))) is not None
    [log] = await _audits(admin_engine, tid)
    assert log["changes"]["plan_code"] == {"old": None, "new": "trial"}

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE tenant_plans SET status = 'purge_pending', purge_after = now() "
                "WHERE tenant_id = :t"
            ),
            {"t": tid},
        )
    await admin.assign(
        platform, str(tid), operator="budi", plan_code="business", status="active", apply=True
    )
    assert (await _plan(admin_engine, tid))["purge_after"] is None


async def test_override_set_unset_and_parallel_runs(
    platform: Factory, admin_engine: AsyncEngine
) -> None:
    tid = await _tenant(admin_engine, plan="starter", status="active")

    async def run(**kwargs: Any) -> admin.Change:
        return await admin.override(platform, str(tid), operator="ani", apply=True, **kwargs)

    await asyncio.gather(run(sets=["max_users=7"]), run(sets=["max_branches=0"]))
    row = await _plan(admin_engine, tid)
    assert row["overrides"] == {"max_users": 7, "max_branches": 0} and row["version"] == 3
    await run(unsets=["max_users"])
    assert (await _plan(admin_engine, tid))["overrides"] == {"max_branches": 0}
    assert not (await run(unsets=["max_users"])).changed
    assert len(await _audits(admin_engine, tid)) == 3


async def test_parallel_assign_on_missing_row_inserts_once(
    platform: Factory, admin_engine: AsyncEngine
) -> None:
    tid = await _tenant(admin_engine)
    results = await asyncio.gather(
        *(
            admin.assign(
                platform, str(tid), operator="ani", plan_code=code, status="active", apply=True
            )
            for code in ("starter", "business")
        )
    )
    assert all(r.applied for r in results)
    assert (await _plan(admin_engine, tid))["version"] == 2


@pytest.mark.parametrize("existing", [True, False])
async def test_audit_failure_rolls_back_plan_change(
    platform: Factory,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    existing: bool,
) -> None:
    tid = await _tenant(
        admin_engine, **({"plan": "business", "status": "active"} if existing else {})
    )
    before = await _plan(admin_engine, tid)

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(admin, "record_event", boom)
    with pytest.raises(RuntimeError, match="audit down"):
        await admin.assign(
            platform, str(tid), operator="ani", plan_code="starter", status="active", apply=True
        )
    assert await _plan(admin_engine, tid) == before


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"plan_code": "gold"}, "unknown plan"),
        ({"status": "paused"}, "unknown status"),
        ({"trial_ends_at": datetime(2027, 1, 1)}, "timezone"),
        ({"operator": "a b"}, "--operator"),
        ({"operator": "x" * 33}, "--operator"),
        ({"operator": "budi\n"}, "--operator"),
        ({"ref": "no-such-tenant"}, "unknown tenant"),
        ({"ref": str(uuid7())}, "unknown tenant"),
    ],
)
async def test_assign_rejects_invalid_input_without_writing(
    platform: Factory, admin_engine: AsyncEngine, changes: dict[str, Any], message: str
) -> None:
    tid = await _tenant(admin_engine, plan="business", status="active")
    before = await _plan(admin_engine, tid)
    kwargs: dict[str, Any] = {"operator": "ani", "plan_code": "starter", "status": "active"}
    kwargs |= changes
    with pytest.raises(admin.PlanAdminError, match=message):
        await admin.assign(platform, kwargs.pop("ref", str(tid)), apply=True, **kwargs)
    assert await _plan(admin_engine, tid) == before and await _audits(admin_engine, tid) == []


@pytest.mark.parametrize(
    ("sets", "unsets"),
    [
        (["modules=1"], []),
        (["bogus=1"], []),
        (["max_users=-1"], []),
        (["max_users=1.5"], []),
        (["max_users=null"], []),
        (["max_users"], []),
        (["max_users=1", "max_users=2"], []),
        (["max_users=1"], ["max_users"]),
        ([], ["modules"]),
        ([], []),
    ],
)
def test_override_rejects_invalid_input(sets: list[str], unsets: list[str]) -> None:
    with pytest.raises(admin.PlanAdminError):
        admin.parse_overrides(sets, unsets)


@pytest.mark.parametrize("value", ["2027-01-01T00:00:00", "2027-01-01", "tomorrow"])
def test_trial_end_requires_timezone(value: str) -> None:
    with pytest.raises(admin.PlanAdminError):
        admin.parse_trial_end(value)


async def test_override_without_row_and_app_runtime_are_rejected(
    platform: Factory, session_factory: Factory, admin_engine: AsyncEngine
) -> None:
    bare = await _tenant(admin_engine)
    with pytest.raises(admin.PlanAdminError, match="assign"):
        await admin.override(platform, str(bare), operator="ani", sets=["max_users=1"], apply=True)
    tid = await _tenant(admin_engine, plan="business", status="active")
    # `app_runtime` asli boleh SELECT `tenants` (infra/sql/app_runtime.sql); samakan role uji.
    async with admin_engine.begin() as conn:
        await conn.execute(text(f"GRANT SELECT ON tenants TO {APP_TEST_ROLE}"))
    async with session_factory() as session:
        assert await session.scalar(text("SELECT current_user")) == APP_TEST_ROLE
    for apply in (False, True):
        with pytest.raises(admin.PlanAdminError, match="owner credentials"):
            await admin.assign(
                session_factory,
                str(tid),
                operator="ani",
                plan_code="enterprise",
                status="active",
                apply=apply,
            )
    assert (await _plan(admin_engine, tid))["plan_code"] == "business"


def test_cli_end_to_end_never_prints_credentials(
    database_url: str,
    rls_tables: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def seed() -> UUID:
        engine = create_async_engine(database_url, **engine_options(0))
        try:
            return await _tenant(engine)
        finally:
            await engine.dispose()

    tid = asyncio.run(seed())
    url = database_url.replace("+asyncpg", "")
    monkeypatch.delenv("DATABASE_URL_DIRECT", raising=False)
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", url)
    assign = ["assign", str(tid), "--plan", "starter", "--status", "active", "--operator", "ani"]
    assert cli.main(assign) == 0
    assert "dry run" in capsys.readouterr().out
    assert cli.main([*assign, "--apply"]) == 0
    override = ["override", str(tid), "--operator", "ani", "--apply"]
    assert cli.main([*override, "--set", "max_users=3", "--set", "max_companies=2"]) == 0
    assert cli.main(["show", str(tid)]) == 0
    output = capsys.readouterr()
    assert '"max_users": 3' in output.out and '"max_companies": 2' in output.out
    assert url not in output.out + output.err
    assert cli.main(["show", "nope"]) == 1
    assert "unknown tenant" in capsys.readouterr().err

    for bad in (
        "postgresql://erp:s3cretpw@127.0.0.1:1/erp",
        "postgresql://erp:s3c/ret#pw@127.0.0.1:x/erp",
        "s3cretpw-not-a-url",
    ):
        monkeypatch.setenv("DATABASE_URL_UNPOOLED", bad)
        assert cli.main(["show", str(tid)]) == 1
        output = capsys.readouterr()
        assert "s3c" not in output.out + output.err and "ret#pw" not in output.err
