"""Migrasi 0010 pada database bersih: down ke 0009 → up, `alembic check`, hak role runtime asli."""

from typing import Any

import pytest
from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.ids import uuid7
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


async def test_0019_downgrade_refuses_duplicate_scope_without_changes(
    clean_db: AsyncEngine,  # noqa: F811
) -> None:
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    async def state() -> tuple[str, str, int]:
        async with clean_db.connect() as conn:
            row = await conn.execute(
                text(
                    "SELECT (SELECT version_num FROM alembic_version), "
                    "pg_get_indexdef('uq_number_series_scope'::regclass), "
                    "(SELECT count(*) FROM number_series)"
                )
            )
            return tuple(row.one())  # type: ignore[return-value]

    tenant, company = uuid7(), uuid7()
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "0019")
        await conn.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:t, 'T', 't')"), {"t": tenant}
        )
        await conn.execute(
            text(
                "INSERT INTO companies (id, tenant_id, code, legal_name, timezone, "
                "functional_currency, default_language, fiscal_year_start_month) "
                "VALUES (:c, :t, 'HQ', 'PT', 'UTC', 'IDR', 'id', 1)"
            ),
            {"c": company, "t": tenant},
        )
        for active in (True, False):
            await conn.execute(
                text(
                    "INSERT INTO number_series (id, tenant_id, company_id, doc_type, pattern, "
                    "active) VALUES (:i, :t, :c, 'inv', '{SEQ}', :a)"
                ),
                {"i": uuid7(), "t": tenant, "c": company, "a": active},
            )
    before = await state()
    assert "active" in before[1]
    with pytest.raises(DBAPIError, match="downgrade 0019 ditolak"):
        async with clean_db.begin() as conn:
            await conn.run_sync(run, command.downgrade, "0018")
    assert await state() == before

    async with clean_db.begin() as conn:
        await conn.execute(text("UPDATE number_series SET deleted_at = now() WHERE NOT active"))
        await conn.run_sync(run, command.downgrade, "0018")
    version, index, rows = await state()
    assert (version, rows) == ("0018", 2)
    assert "active" not in index and "NULLS NOT DISTINCT" in index
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "0019")
    assert await state() == ("0019", before[1], 2)
