"""Migrasi 0009 pada database bersih: up/down/up, `alembic check`, dan hak `app_runtime` asli."""

# ruff: noqa: S608  # nama tabel/partisi dari katalog, bukan input pengguna

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.db import to_async_url
from app.core.ids import uuid7
from tests.integration.conftest import BACKEND_DIR

ROLE = "app_runtime"


def _config(connection: Connection) -> Config:
    config = Config()
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.attributes["connection"] = connection
    return config


@pytest.fixture
async def clean_db(database_url: str, admin_engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    """Database kosong sementara + role `app_runtime` (dibuat bila belum ada, lalu dibuang)."""
    name = f"erp_audit_mig_{uuid4().hex[:8]}"
    created_role = False
    async with admin_engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        if not await conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": ROLE}):
            await conn.execute(text(f"CREATE ROLE {ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS"))
            created_role = True
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(to_async_url(database_url)).set(database=name)
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()
        async with admin_engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            if created_role:
                await conn.execute(text(f"DROP ROLE IF EXISTS {ROLE}"))


async def _exists(conn: AsyncConnection, query: str) -> bool:
    return bool(await conn.scalar(text(query)))


async def test_migration_up_down_up_and_alembic_check_on_clean_db(clean_db: AsyncEngine) -> None:
    def head_and_parent(connection: Connection) -> tuple[str, str]:
        script = ScriptDirectory.from_config(_config(connection))
        revision = script.get_revision("0009")
        assert revision is not None and isinstance(revision.down_revision, str)
        return script.get_current_head() or "", revision.down_revision

    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    async with clean_db.begin() as conn:
        head, parent = await conn.run_sync(head_and_parent)
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(conn, "SELECT to_regclass('public.audit_log') IS NOT NULL")
        partitions = await conn.scalar(
            text("SELECT count(*) FROM pg_inherits WHERE inhparent = 'audit_log'::regclass")
        )
        assert partitions == 26  # 2026-12 .. 2028-12 (25 bulan) + DEFAULT
        assert await _exists(conn, "SELECT to_regproc('audit_log_create_partition') IS NOT NULL")
        await conn.run_sync(run, command.check)  # model == migrasi (partisi diabaikan)

    async with clean_db.begin() as conn:
        assert head == "0009"  # re-chain oleh PM: sesuaikan bila ada migrasi setelahnya
        await conn.run_sync(run, command.downgrade, parent)
        assert not await _exists(conn, "SELECT to_regclass('public.audit_log') IS NOT NULL")
        assert not await _exists(
            conn, "SELECT to_regproc('audit_log_create_partition') IS NOT NULL"
        )
        assert not await _exists(
            conn, "SELECT to_regproc('audit_log_secure_partition') IS NOT NULL"
        )
        left = await conn.scalar(
            text("SELECT count(*) FROM pg_class WHERE relname LIKE 'audit_log%'")
        )
        assert left == 0

    async with clean_db.begin() as conn:  # upgrade ulang setelah downgrade
        await conn.run_sync(run, command.upgrade, "head")
        assert await _exists(conn, "SELECT to_regclass('public.audit_log_default') IS NOT NULL")


async def test_real_app_runtime_role_is_append_only_and_tenant_isolated(
    clean_db: AsyncEngine,
) -> None:
    async with clean_db.begin() as conn:
        await conn.run_sync(lambda c: command.upgrade(_config(c), "head"))
        await conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {ROLE}"))
    a, b = uuid7(), uuid7()

    async def as_runtime(tenant: Any, sql: str, **params: Any) -> Any:
        async with clean_db.connect() as conn, conn.begin():
            await conn.execute(text(f"SET LOCAL ROLE {ROLE}"))
            if tenant is not None:
                await conn.execute(
                    text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)}
                )
            result = await conn.execute(text(sql), params)
            return result.all() if result.returns_rows else None

    insert = (
        "INSERT INTO audit_log (id, tenant_id, action, source) VALUES (:id, :t, 'create', 'api')"
    )
    await as_runtime(a, insert, id=uuid7(), t=a)
    await as_runtime(b, insert, id=uuid7(), t=b)
    assert len(await as_runtime(a, "SELECT * FROM audit_log")) == 1
    assert await as_runtime(None, "SELECT * FROM audit_log") == []

    async with clean_db.connect() as conn:
        partitions = [
            r[0]
            for r in await conn.execute(
                text("SELECT inhrelid::regclass::text FROM pg_inherits ORDER BY 1")
            )
        ]
        privileges = (
            await conn.execute(
                text(
                    "SELECT has_table_privilege(:r, 'audit_log', 'UPDATE, DELETE, TRUNCATE'), "
                    "has_table_privilege(:r, 'audit_log', 'SELECT'), "
                    "has_table_privilege(:r, 'audit_log', 'INSERT')"
                ),
                {"r": ROLE},
            )
        ).one()
    assert tuple(privileges) == (False, True, True)
    for table in ["audit_log", *partitions]:
        for statement in (
            f"UPDATE {table} SET action = 'delete'",
            f"DELETE FROM {table}",
            f"TRUNCATE {table}",
        ):
            with pytest.raises(DBAPIError):
                await as_runtime(a, statement)
    for table in partitions:  # tidak ada hak langsung ke partisi (baca pun tidak)
        with pytest.raises(DBAPIError):
            await as_runtime(a, f"SELECT count(*) FROM {table}")
    assert len(await as_runtime(a, "SELECT * FROM audit_log")) == 1
