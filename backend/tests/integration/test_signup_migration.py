"""Migrasi 0031 pada database bersih: up, down ke 0030, up; `alembic check`, hak role runtime."""

from typing import Any

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.test_audit_migration import ROLE, _config, _exists, clean_db  # noqa: F401

TABLE = "SELECT to_regclass('public.auth_signups') IS NOT NULL"
FUNCTION = "SELECT to_regprocedure('platform_create_tenant(text, text)') IS NOT NULL"


async def test_up_down_up_and_runtime_grants(clean_db: AsyncEngine) -> None:  # noqa: F811
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        await conn.run_sync(run, command.check)
        tenants = "SELECT has_table_privilege(:r, 'tenants', :p)"
        granted = {
            p: await conn.scalar(text(tenants), {"r": ROLE, "p": p})
            for p in ("SELECT", "INSERT", "UPDATE", "DELETE")
        }
        assert granted == {"SELECT": True, "INSERT": False, "UPDATE": False, "DELETE": False}
        fn = (
            await conn.execute(
                text(
                    "SELECT p.prosecdef, p.proconfig, p.proacl::text[] FROM pg_proc p "
                    "WHERE p.oid = 'platform_create_tenant(text, text)'::regprocedure"
                )
            )
        ).one()
        assert fn[0] is True and fn[1] == ["search_path=pg_catalog, public, pg_temp"]
        assert not [a for a in fn[2] if a.startswith("=")], fn[2]  # PUBLIC tanpa EXECUTE
        assert any(a.startswith(f"{ROLE}=X/") for a in fn[2]), fn[2]
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0030")
        assert not await _exists(conn, TABLE) and not await _exists(conn, FUNCTION)
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(conn, TABLE) and await _exists(conn, FUNCTION)
