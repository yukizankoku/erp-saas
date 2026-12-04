"""Migrasi 0010 pada database bersih: down ke 0009 → up, `alembic check`, hak role runtime asli."""

from typing import Any

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.test_audit_migration import ROLE, _config, _exists, clean_db  # noqa: F401


async def test_up_down_up_and_runtime_grants(clean_db: AsyncEngine) -> None:  # noqa: F811
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(conn, "SELECT to_regclass('public.number_series') IS NOT NULL")
        await conn.run_sync(run, command.check)
        rls = await conn.scalar(
            text(
                "SELECT count(*) FROM pg_class WHERE relname IN "
                "('number_series', 'number_series_counters') "
                "AND relrowsecurity AND relforcerowsecurity"
            )
        )
        assert rls == 2
        grants = (
            await conn.execute(
                text(
                    "SELECT has_table_privilege(:r, 'number_series', 'SELECT, INSERT, UPDATE'), "
                    "has_table_privilege(:r, 'number_series_counters', 'DELETE'), "
                    "has_table_privilege(:r, 'number_series', 'DELETE')"
                ),
                {"r": ROLE},
            )
        ).one()
        assert tuple(grants) == (True, False, False)
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0009")
        assert not await _exists(conn, "SELECT to_regclass('public.number_series') IS NOT NULL")
        assert not await _exists(
            conn, "SELECT to_regclass('public.number_series_counters') IS NOT NULL"
        )
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(conn, "SELECT to_regclass('public.number_series') IS NOT NULL")
