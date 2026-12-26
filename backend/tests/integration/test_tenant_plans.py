"""`tenant_plans`, `platform_start_trial`, EntitlementService (PostgreSQL; ADR 0020 §3, §4, §9)."""

# nama tabel/role konstanta modul, bukan input pengguna

import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

from app.core.ids import uuid7
from app.core.plans import service as plan_service
from app.core.plans.catalog import EMPTY_ENTITLEMENTS, PLAN_CODES, PLANS
from app.core.plans.service import CACHE_KEY, FAIL_CLOSED_PLAN, EntitlementService
from app.core.tenancy.context import tenant_context
from tests.integration.conftest import APP_TEST_ROLE
from tests.integration.test_audit_migration import ROLE, _config, _exists, clean_db  # noqa: F401

Factory = async_sessionmaker[AsyncSession]


def _run(connection: Connection, fn: Any, *args: Any) -> None:
    fn(_config(connection), *args)


async def _new_tenant(conn: AsyncConnection) -> UUID:
    tid = uuid7()
    await conn.execute(
        text("INSERT INTO tenants (id, name, slug) VALUES (:id, 'T', :slug)"),
        {"id": tid, "slug": f"t-{tid.hex}"},
    )
    return tid


async def _denied(conn: AsyncConnection, sql: str, params: dict[str, Any]) -> bool:
    """Jalankan `sql` di savepoint; True bila ditolak (hak / constraint)."""
    try:
        async with conn.begin_nested():
            await conn.execute(text(sql), params)
    except DBAPIError:
        return True
    return False


async def _bind(conn: AsyncConnection, tid: UUID | None) -> None:
    await conn.execute(
        text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tid) if tid else ""}
    )


async def _trial_sqlstate(conn: AsyncConnection, tid: UUID) -> str:
    """SQLSTATE penolakan `platform_start_trial` (gagal bila panggilan justru berhasil)."""
    with pytest.raises(DBAPIError) as exc:
        async with conn.begin_nested():
            await conn.execute(text("SELECT platform_start_trial(:t)"), {"t": tid})
    return str(getattr(exc.value.orig, "sqlstate", ""))


async def _row(conn: AsyncConnection, tid: UUID) -> tuple[Any, ...] | None:
    row = (
        await conn.execute(
            text(
                "SELECT plan_code, status, trial_ends_at, updated_at, version "
                "FROM tenant_plans WHERE tenant_id = :t"
            ),
            {"t": tid},
        )
    ).one_or_none()
    return tuple(row) if row is not None else None


async def _audit_check(conn: AsyncConnection) -> str:
    return str(
        await conn.scalar(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_audit_log_action' AND conrelid = 'audit_log'::regclass"
            )
        )
    )


# ------------------------------------------------------------------ migrasi + hak app_runtime asli


async def test_migration_backfill_grants_trial_function_and_down_up(
    clean_db: AsyncEngine,  # noqa: F811
) -> None:
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "0017")
        old_tenant = await _new_tenant(conn)
        assert "plan_change" not in await _audit_check(conn)
        await conn.run_sync(_run, command.upgrade, "head")
        await conn.run_sync(_run, command.check)

        # Backfill (Keputusan PO 2): tenant lama → business/active.
        row = await _row(conn, old_tenant)
        assert row is not None and row[:3] == ("business", "active", None)

        # CHECK plan_code persis katalog; status/overrides ditolak bila tak valid.
        plan_check = str(
            await conn.scalar(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_tenant_plans_plan_code'"
                )
            )
        )
        assert tuple(re.findall(r"'([a-z_]+)'::", plan_check)) == PLAN_CODES, plan_check
        other = await _new_tenant(conn)
        ins = "INSERT INTO tenant_plans (tenant_id, plan_code, status, overrides) VALUES "
        for bad in (
            ins + "(:t, 'gold', 'active', '{}')",
            ins + "(:t, 'trial', 'paused', '{}')",
            ins + "(:t, 'trial', 'trial', '{}')",  # trial tanpa trial_ends_at
            ins + "(:t, 'business', 'active', '[]'::jsonb)",
        ):
            assert await _denied(conn, bad, {"t": other}), bad
        assert "'plan_change'" in await _audit_check(conn)

        # Hak tabel: SELECT saja.
        privs = (
            await conn.execute(
                text(
                    "SELECT has_table_privilege(:r, 'tenant_plans', 'SELECT'), "
                    "has_table_privilege(:r, 'tenant_plans', 'INSERT'), "
                    "has_table_privilege(:r, 'tenant_plans', 'UPDATE'), "
                    "has_table_privilege(:r, 'tenant_plans', 'DELETE'), "
                    "has_table_privilege(:r, 'tenant_plans', 'TRUNCATE')"
                ),
                {"r": ROLE},
            )
        ).one()
        assert tuple(privs) == (True, False, False, False, False)

        # Fungsi: SECURITY DEFINER, search_path dikunci, EXECUTE hanya app_runtime (bukan PUBLIC).
        fn = (
            await conn.execute(
                text(
                    "SELECT p.prosecdef, p.proconfig, p.proacl::text[] FROM pg_proc p "
                    "WHERE p.oid = 'platform_start_trial(uuid)'::regprocedure"
                )
            )
        ).one()
        assert fn[0] is True
        assert fn[1] == ["search_path=pg_catalog, public, pg_temp"]
        acl = fn[2]
        assert not [a for a in acl if a.startswith("=")], acl  # PUBLIC tanpa EXECUTE
        assert any(a.startswith(f"{ROLE}=X/") for a in acl), acl
        assert await conn.scalar(
            text("SELECT has_function_privilege(:r, 'platform_start_trial(uuid)', 'EXECUTE')"),
            {"r": ROLE},
        )

        # Sebagai app_runtime: tulis langsung ditolak; trial hanya lewat fungsi, sekali.
        fresh = await _new_tenant(conn)
        suspended = await _new_tenant(conn)
        await conn.execute(
            text("UPDATE tenants SET status = 'suspended' WHERE id = :t"), {"t": suspended}
        )
        await conn.execute(text(f"SET LOCAL ROLE {ROLE}"))
        assert await conn.scalar(text("SELECT count(*) FROM tenant_plans")) == 1
        for sql in (
            "INSERT INTO tenant_plans (tenant_id, plan_code, status) "
            "VALUES (:t, 'enterprise', 'active')",
            "UPDATE tenant_plans SET plan_code = 'enterprise' WHERE tenant_id = :o",
            "UPDATE tenant_plans SET overrides = '{\"max_users\": 999}' WHERE tenant_id = :o",
            "DELETE FROM tenant_plans WHERE tenant_id = :o",
        ):
            assert await _denied(conn, sql, {"t": fresh, "o": old_tenant}), sql
        assert await _denied(conn, "TRUNCATE tenant_plans", {})

        before = await conn.scalar(text("SELECT now()"))
        start = text("SELECT platform_start_trial(:t)")
        denied = "42501"  # insufficient_privilege
        assert await _trial_sqlstate(conn, fresh) == denied  # tanpa konteks
        await _bind(conn, None)
        assert await _trial_sqlstate(conn, fresh) == denied  # konteks kosong
        await _bind(conn, old_tenant)
        assert await _trial_sqlstate(conn, fresh) == denied  # lintas tenant
        await _bind(conn, suspended)
        assert await _trial_sqlstate(conn, suspended) == denied
        assert await _row(conn, fresh) is None and await _row(conn, suspended) is None

        await _bind(conn, fresh)
        assert await conn.scalar(start, {"t": fresh}) is True
        first = await _row(conn, fresh)
        assert first is not None and first[:2] == ("trial", "trial")
        assert first[2] == before + timedelta(days=30)  # now() = awal transaksi; PO 26 Des: 30 hari
        assert await conn.scalar(start, {"t": fresh}) is False  # kedua: tidak mengubah apa pun
        assert await _row(conn, fresh) == first
        await _bind(conn, old_tenant)
        assert await conn.scalar(start, {"t": old_tenant}) is False  # tidak menimpa paket
        assert (await _row(conn, old_tenant) or ())[:2] == ("business", "active")
        ghost = uuid7()
        await _bind(conn, ghost)
        assert await _trial_sqlstate(conn, ghost) == "23503"  # foreign_key_violation
        assert await _denied(conn, "SELECT platform_start_trial(NULL)", {})
        await conn.execute(text("RESET ROLE"))
        # Jejak `plan_change` yang sudah ada tidak boleh menghalangi downgrade (log append-only).
        await conn.execute(
            text(
                "INSERT INTO audit_log (id, tenant_id, action, source) "
                "VALUES (:id, :t, 'plan_change', 'system')"
            ),
            {"id": uuid7(), "t": old_tenant},
        )
    plan_changes = text("SELECT count(*) FROM audit_log WHERE action = 'plan_change'")

    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.downgrade, "0017")
        assert await conn.scalar(plan_changes) == 1
        assert not await _exists(conn, "SELECT to_regclass('public.tenant_plans') IS NOT NULL")
        assert not await _exists(
            conn, "SELECT to_regprocedure('platform_start_trial(uuid)') IS NOT NULL"
        )
        assert "plan_change" not in await _audit_check(conn)
        assert await _exists(conn, "SELECT to_regclass('public.approval_requests') IS NOT NULL")
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "head")
        assert await _exists(conn, "SELECT to_regclass('public.tenant_plans') IS NOT NULL")
        assert await conn.scalar(text("SELECT count(*) FROM tenant_plans")) == 4  # backfill ulang


async def test_0021_trial_duration_down_up_keeps_function_privileges(
    clean_db: AsyncEngine,  # noqa: F811
) -> None:
    """0021 (PO 26 Des: trial 30 hari) hanya mengganti durasi; downgrade kembali ke 14 hari dan
    `CREATE OR REPLACE` tidak mengubah SECURITY DEFINER, search_path, maupun hak EXECUTE."""
    fn = text(
        "SELECT pg_get_functiondef(p.oid), p.prosecdef, p.proconfig, p.proacl::text[] "
        "FROM pg_proc p WHERE p.oid = 'platform_start_trial(uuid)'::regprocedure"
    )

    async def state(conn: AsyncConnection) -> tuple[str, bool, list[str], list[str]]:
        row = (await conn.execute(fn)).one()
        return row[0], row[1], row[2], row[3]

    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "head")
        body, secdef, config, acl = await state(conn)
        assert "interval '30 days'" in body and "'14 days'" not in body
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.downgrade, "0020")
        down = await state(conn)
        assert "interval '14 days'" in down[0] and "'30 days'" not in down[0]
        assert down[1:] == (secdef, config, acl)
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "head")
        assert await state(conn) == (body, secdef, config, acl)


# ------------------------------------------------------------------ EntitlementService


@pytest.fixture
async def tenants(admin_engine: AsyncEngine, rls_tables: None) -> AsyncIterator[dict[str, UUID]]:
    """Tenant uji dengan baris paket beragam (ditulis role admin = platform)."""
    now = datetime.now(UTC)
    rows: dict[str, tuple[str, str, datetime | None, dict[str, Any]]] = {
        "business": ("business", "active", None, {}),
        "override": ("trial", "trial", now + timedelta(days=3), {"max_users": 8, "bogus": 1}),
        "bad_type": ("trial", "trial", now + timedelta(days=3), {"max_users": "8"}),
        "expired": ("trial", "trial", now - timedelta(seconds=1), {}),
        "starter": ("starter", "active", None, {}),
    }
    ids: dict[str, UUID] = {}
    async with admin_engine.begin() as conn:
        for name, (code, status, ends, overrides) in rows.items():
            tid = ids[name] = await _new_tenant(conn)
            await conn.execute(
                text(
                    "INSERT INTO tenant_plans (tenant_id, plan_code, status, trial_ends_at, "
                    "overrides) VALUES (:t, :c, :s, :e, CAST(:o AS jsonb))"
                ),
                {"t": tid, "c": code, "s": status, "e": ends, "o": json.dumps(overrides)},
            )
        ids["missing"] = await _new_tenant(conn)
    yield ids


async def _current(factory: Factory, tenant: UUID) -> Any:
    async with factory() as session:
        with tenant_context(tenant):
            return await EntitlementService(session).current()


async def test_service_reads_own_row_with_effective_status_and_overrides(
    session_factory: Factory, tenants: dict[str, UUID]
) -> None:
    business = await _current(session_factory, tenants["business"])
    assert (business.plan_code, business.status) == ("business", "active")
    assert business.limits == PLANS["business"].entitlements

    override = await _current(session_factory, tenants["override"])
    assert override.status == "trial" and override.limits.max_users == 8
    assert override.limits.max_companies == PLANS["trial"].entitlements.max_companies

    bad = await _current(session_factory, tenants["bad_type"])
    assert bad.limits == PLANS["trial"].entitlements  # salah tipe → nilai katalog

    expired = await _current(session_factory, tenants["expired"])
    assert (expired.plan_code, expired.status) == ("trial", "read_only")
    assert expired.limits == PLANS["trial"].entitlements


async def test_service_fails_closed_without_row_or_with_unknown_code(
    session_factory: Factory,
    tenants: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("ERROR", logger="app.core.plans.service"):
        missing = await _current(session_factory, tenants["missing"])
        assert missing == FAIL_CLOSED_PLAN
        # Kode di DB yang sudah tak ada di katalog (mis. deploy mundur) → fail-closed.
        monkeypatch.setattr(
            plan_service, "PLANS", {k: v for k, v in PLANS.items() if k != "starter"}
        )
        unknown = await _current(session_factory, tenants["starter"])
    assert unknown == FAIL_CLOSED_PLAN
    assert unknown.status == "read_only" and unknown.limits == EMPTY_ENTITLEMENTS
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) >= 2


async def test_service_isolation_and_transaction_scoped_cache(
    session_factory: Factory, tenants: dict[str, UUID], admin_engine: AsyncEngine
) -> None:
    a, b = tenants["business"], tenants["expired"]
    async with session_factory() as session:
        with tenant_context(a):
            svc = EntitlementService(session)
            assert (await svc.current()).plan_code == "business"
            assert await svc.limit("max_users") == PLANS["business"].entitlements.max_users
            assert session.info[CACHE_KEY][0] == a
            # Paket berubah di tengah transaksi: cache transaksi tetap dipakai (satu SELECT).
            async with admin_engine.begin() as conn:
                await conn.execute(
                    text("UPDATE tenant_plans SET plan_code = 'enterprise' WHERE tenant_id = :t"),
                    {"t": a},
                )
            assert (await svc.current()).plan_code == "business"
        await session.rollback()
        # Konteks tenant lain pada session yang sama tidak memakai cache tenant A.
        with tenant_context(b):
            other = await EntitlementService(session).current()
        assert other.plan_code == "trial" and other.status == "read_only"
    # Request berikutnya langsung melihat perubahan.
    fresh = await _current(session_factory, a)
    assert fresh.plan_code == "enterprise" and fresh.limits.max_users is None


async def test_service_fails_closed_on_unknown_status(
    session_factory: Factory,
    tenants: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # CHECK DB melarang status asing; simulasikan deploy yang tak mengenal status tersimpan.
    monkeypatch.setattr(plan_service, "STATUSES", ("trial",))
    with caplog.at_level("ERROR", logger="app.core.plans.service"):
        assert await _current(session_factory, tenants["business"]) == FAIL_CLOSED_PLAN
    assert any("unknown plan code/status" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("end", ["commit", "rollback"])
async def test_service_cache_is_dropped_at_transaction_end(
    session_factory: Factory, tenants: dict[str, UUID], admin_engine: AsyncEngine, end: str
) -> None:
    a = tenants["business"]
    async with session_factory() as session:
        with tenant_context(a):
            svc = EntitlementService(session)
            assert (await svc.current()).plan_code == "business"
            async with session.begin_nested():
                pass
            assert CACHE_KEY in session.info  # savepoint tidak membuang cache
            async with admin_engine.begin() as conn:
                await conn.execute(
                    text("UPDATE tenant_plans SET plan_code = 'enterprise' WHERE tenant_id = :t"),
                    {"t": a},
                )
            await getattr(session, end)()
            assert CACHE_KEY not in session.info
            assert (await svc.current()).plan_code == "enterprise"


async def test_service_cache_is_dropped_on_savepoint_rollback(
    session_factory: Factory, tenants: dict[str, UUID]
) -> None:
    tenant = tenants["missing"]
    async with session_factory() as session:
        with tenant_context(tenant):
            svc = EntitlementService(session)
            savepoint = await session.begin_nested()
            await session.execute(text("SELECT platform_start_trial(:t)"), {"t": tenant})
            assert (await svc.current()).plan_code == "trial"
            await savepoint.rollback()  # baris paket batal; cache tak boleh tetap "trial"
            assert await svc.current() == FAIL_CLOSED_PLAN
        await session.rollback()


async def test_test_role_cannot_write_tenant_plans(
    session_factory: Factory, tenants: dict[str, UUID]
) -> None:
    """Role uji (setara app_runtime, hak dari GRANTS_SQL migrasi) hanya SELECT."""
    async with session_factory() as session:
        conn = await session.connection()
        for sql in (
            "UPDATE tenant_plans SET plan_code = 'enterprise' WHERE tenant_id = :t",
            "DELETE FROM tenant_plans WHERE tenant_id = :t",
        ):
            assert await _denied(conn, sql, {"t": tenants["business"]}), sql
        assert await conn.scalar(text("SELECT current_user")) == APP_TEST_ROLE
        await session.rollback()
