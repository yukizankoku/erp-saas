"""Migrasi 0017 pada database bersih: up, down ke 0016, up; `alembic check`, RLS, hak runtime."""

from typing import Any

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.test_audit_migration import ROLE, _config, _exists, clean_db  # noqa: F401

TABLES = (
    "approval_flows",
    "approval_flow_versions",
    "approval_flow_routes",
    "approval_flow_levels",
    "approval_requests",
    "approval_actions",
)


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
            expected_update = table != "approval_actions"  # log append-only
            grants = (
                await conn.execute(
                    text(
                        "SELECT has_table_privilege(:r, :t, 'SELECT, INSERT'), "
                        "has_table_privilege(:r, :t, 'UPDATE'), "
                        "has_table_privilege(:r, :t, 'DELETE'), "
                        "has_table_privilege(:r, :t, 'TRUNCATE')"
                    ),
                    {"r": ROLE, "t": table},
                )
            ).one()
            assert tuple(grants) == (True, expected_update, False, False), table
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0016")
        for table in TABLES:
            assert not await _exists(conn, f"SELECT to_regclass('public.{table}') IS NOT NULL")
        assert await _exists(conn, "SELECT to_regclass('public.notifications') IS NOT NULL")
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        for table in TABLES:
            assert await _exists(conn, f"SELECT to_regclass('public.{table}') IS NOT NULL")
