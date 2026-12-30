"""Migrasi 0030 pada database bersih: up, down ke 0029, up; `alembic check`, RLS, hak runtime."""

from typing import Any

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.test_audit_migration import ROLE, _config, _exists, clean_db  # noqa: F401

TABLE = "SELECT to_regclass('public.saved_views') IS NOT NULL"


async def test_up_down_up_rls_and_runtime_grants(clean_db: AsyncEngine) -> None:  # noqa: F811
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        await conn.run_sync(run, command.check)
        assert await _exists(
            conn,
            "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
            "WHERE relname = 'saved_views'",
        )
        grants = (
            await conn.execute(
                text(
                    "SELECT has_table_privilege(:r, 'saved_views', 'SELECT'), "
                    "has_table_privilege(:r, 'saved_views', 'INSERT'), "
                    "has_table_privilege(:r, 'saved_views', 'UPDATE'), "
                    "has_table_privilege(:r, 'saved_views', 'DELETE'), "
                    "has_table_privilege(:r, 'saved_views', 'TRUNCATE')"
                ),
                {"r": ROLE},
            )
        ).one()
        assert tuple(grants) == (True, True, True, True, False)
        names = await conn.execute(
            text("SELECT indexname FROM pg_indexes WHERE tablename = 'saved_views'")
        )
        assert {"uq_saved_views_name", "uq_saved_views_default"} <= set(names.scalars())
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0029")
        assert not await _exists(conn, TABLE)
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(conn, TABLE)
