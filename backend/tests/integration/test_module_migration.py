"""Migrasi 0011 pada database bersih: down ke 0010 → up, `alembic check`, hak role runtime asli."""

from typing import Any

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.test_audit_migration import ROLE, _config, _exists, clean_db  # noqa: F401


async def test_up_down_up_and_runtime_grants(clean_db: AsyncEngine) -> None:  # noqa: F811
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(conn, "SELECT to_regclass('public.tenant_modules') IS NOT NULL")
        await conn.run_sync(run, command.check)
        rls = await conn.scalar(
            text(
                "SELECT count(*) FROM pg_class WHERE relname = 'tenant_modules' "
                "AND relrowsecurity AND relforcerowsecurity"
            )
        )
        assert rls == 1
        grants = (
            await conn.execute(
                text(
                    "SELECT has_table_privilege(:r, 'tenant_modules', 'SELECT, INSERT, UPDATE'), "
                    "has_table_privilege(:r, 'tenant_modules', 'DELETE')"
                ),
                {"r": ROLE},
            )
        ).one()
        assert tuple(grants) == (True, False)
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0010")
        assert not await _exists(conn, "SELECT to_regclass('public.tenant_modules') IS NOT NULL")
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(conn, "SELECT to_regclass('public.tenant_modules') IS NOT NULL")


async def test_recycle_migration_0012_up_down_up(clean_db: AsyncEngine) -> None:  # noqa: F811
    """0012: CHECK `audit_log.action` menerima `purge`; downgrade menolak `purge` baru."""

    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    insert = (
        "INSERT INTO audit_log (id, tenant_id, action, source) "
        "VALUES (gen_random_uuid(), gen_random_uuid(), :a, 'system')"
    )
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        await conn.run_sync(run, command.check)
        await conn.execute(text("SET LOCAL row_security = off"))
        await conn.execute(text(insert), {"a": "purge"})
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0011")
    async with clean_db.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text("SET LOCAL row_security = off"))
            await conn.execute(text(insert), {"a": "delete"})
            try:
                await conn.execute(text(insert), {"a": "purge"})
            except IntegrityError:
                pass
            else:
                raise AssertionError("downgraded CHECK must reject 'purge'")
        finally:
            await trans.rollback()
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
