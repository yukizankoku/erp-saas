"""Migrasi 0014 pada database bersih: up/down/up, `alembic check`, seed, RLS & hak role runtime."""

from typing import Any

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.money import CURRENCY_DECIMALS
from tests.integration.test_audit_migration import ROLE, _config, _exists, clean_db  # noqa: F401


async def test_up_down_up_seed_and_runtime_grants(clean_db: AsyncEngine) -> None:  # noqa: F811
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        await conn.run_sync(run, command.check)
        rows = (await conn.execute(text("SELECT code, minor_unit FROM currencies"))).all()
        assert {r[0]: r[1] for r in rows} == CURRENCY_DECIMALS
        rls = await conn.scalar(
            text(
                "SELECT count(*) FROM pg_class WHERE relname = 'exchange_rates' "
                "AND relrowsecurity AND relforcerowsecurity"
            )
        )
        assert rls == 1
        grants = (
            await conn.execute(
                text(
                    "SELECT has_table_privilege(:r, 'currencies', 'SELECT'), "
                    "has_table_privilege(:r, 'currencies', 'INSERT, UPDATE, DELETE'), "
                    "has_table_privilege(:r, 'exchange_rates', 'SELECT, INSERT, UPDATE'), "
                    "has_table_privilege(:r, 'exchange_rates', 'DELETE')"
                ),
                {"r": ROLE},
            )
        ).one()
        assert tuple(grants) == (True, False, True, False)
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0011")
        assert not await _exists(conn, "SELECT to_regclass('public.exchange_rates') IS NOT NULL")
        assert not await _exists(conn, "SELECT to_regclass('public.currencies') IS NOT NULL")
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(conn, "SELECT to_regclass('public.exchange_rates') IS NOT NULL")
