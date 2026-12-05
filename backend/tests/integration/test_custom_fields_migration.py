"""Migrasi 0013 pada database bersih: up/down/up, `alembic check`, RLS, hak role runtime asli."""

from typing import Any

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.test_audit_migration import ROLE, _config, _exists, clean_db  # noqa: F401

GIN_TABLES = ("companies", "branches", "warehouses")


async def _leakproof(conn: Any) -> bool:
    return bool(
        await conn.scalar(text("SELECT proleakproof FROM pg_proc WHERE proname = 'jsonb_contains'"))
    )


async def test_up_down_up_rls_grants_and_gin(clean_db: AsyncEngine) -> None:  # noqa: F811
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        await conn.run_sync(run, command.check)  # model == migrasi
        assert await _exists(
            conn, "SELECT to_regclass('public.custom_field_definitions') IS NOT NULL"
        )
        rls = await conn.scalar(
            text(
                "SELECT count(*) FROM pg_class WHERE relname = 'custom_field_definitions' "
                "AND relrowsecurity AND relforcerowsecurity"
            )
        )
        assert rls == 1
        grants = (
            await conn.execute(
                text(
                    "SELECT has_table_privilege(:r, 'custom_field_definitions', "
                    "'SELECT, INSERT, UPDATE'), "
                    "has_table_privilege(:r, 'custom_field_definitions', 'DELETE'), "
                    "has_table_privilege(:r, 'custom_field_definitions', 'TRUNCATE')"
                ),
                {"r": ROLE},
            )
        ).one()
        assert tuple(grants) == (True, False, False)
        for table in GIN_TABLES:
            definition = await conn.scalar(
                text("SELECT indexdef FROM pg_indexes WHERE indexname = :n"),
                {"n": f"ix_{table}_custom_fields"},
            )
            assert definition is not None
            assert "USING gin (custom_fields jsonb_path_ops)" in definition
        assert await _leakproof(conn)  # role migrasi uji = superuser
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0011")
        assert not await _exists(
            conn, "SELECT to_regclass('public.custom_field_definitions') IS NOT NULL"
        )
        left = await conn.scalar(
            text("SELECT count(*) FROM pg_indexes WHERE indexname LIKE 'ix\\_%\\_custom\\_fields'")
        )
        assert left == 0
        assert not await _leakproof(conn)  # kembali ke bawaan PostgreSQL
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(
            conn, "SELECT to_regclass('public.custom_field_definitions') IS NOT NULL"
        )
