"""Migrasi 0015 pada database bersih: up, down ke 0011, up; `alembic check`, RLS, hak runtime."""

from typing import Any

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.test_audit_migration import ROLE, _config, _exists, clean_db  # noqa: F401

TABLES = ("notifications", "notification_preferences", "notification_settings")


async def test_up_down_up_rls_and_runtime_grants(clean_db: AsyncEngine) -> None:  # noqa: F811
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        await conn.run_sync(run, command.check)
        for table in TABLES:
            assert await _exists(conn, f"SELECT to_regclass('public.{table}') IS NOT NULL")
            rls = await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_class WHERE relname = :t "
                    "AND relrowsecurity AND relforcerowsecurity"
                ),
                {"t": table},
            )
            assert rls == 1, table
            grants = (
                await conn.execute(
                    text(
                        "SELECT has_table_privilege(:r, :t, 'SELECT, INSERT, UPDATE'), "
                        "has_table_privilege(:r, :t, 'DELETE'), "
                        "has_table_privilege(:r, :t, 'TRUNCATE')"
                    ),
                    {"r": ROLE, "t": table},
                )
            ).one()
            assert tuple(grants) == (True, False, False), table
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0011")
        for table in TABLES:
            assert not await _exists(conn, f"SELECT to_regclass('public.{table}') IS NOT NULL")
        assert await _exists(conn, "SELECT to_regclass('public.tenant_modules') IS NOT NULL")
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        for table in TABLES:
            assert await _exists(conn, f"SELECT to_regclass('public.{table}') IS NOT NULL")
