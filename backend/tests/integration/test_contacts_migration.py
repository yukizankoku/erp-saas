# ruff: noqa: F811
"""Migrasi 0037 (#422) atas data kontak lama: tidak ada yang hilang, naik maupun turun."""

import io
from argparse import Namespace
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.ids import uuid7
from tests.integration.test_audit_migration import BACKEND_DIR, _config, clean_db  # noqa: F401

KEPT = "SELECT id, tenant_id, code, name, kind, address, payment_days, version, deleted_at"


async def _migrate(engine: AsyncEngine, step: Any, target: str) -> None:
    def run(connection: Connection) -> None:
        step(_config(connection), target)

    async with engine.begin() as conn:
        await conn.run_sync(run)


async def _contacts(conn: AsyncConnection) -> list[Any]:
    return list((await conn.execute(text(f"{KEPT} FROM contacts ORDER BY code"))).all())


async def _seed(conn: AsyncConnection) -> None:
    for tenant, prefix in ((uuid4(), "A"), (uuid4(), "B")):
        company = uuid7()
        await conn.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:t, :p, :p)"),
            {"t": tenant, "p": f"t-{prefix.lower()}"},
        )
        await conn.execute(
            text(
                "INSERT INTO companies (id, tenant_id, code, legal_name, functional_currency, "
                "timezone, default_language, fiscal_year_start_month) "
                "VALUES (:i, :t, 'PT', 'PT', 'IDR', 'Asia/Jakarta', 'id', 1)"
            ),
            {"i": company, "t": tenant},
        )
        for code, days, deleted in (
            ("1", 30, False), ("2", 30, False), ("3", 0, True), ("4", None, False),
            ("5", -5, False),
        ):  # fmt: skip
            await conn.execute(
                text(
                    "INSERT INTO contacts (id, tenant_id, company_id, code, name, kind, address, "
                    "payment_days, deleted_at) VALUES (:i, :t, :c, :code, 'PT', 'supplier', "
                    "'Jalan Lama 1', :days, CASE WHEN :gone THEN now() END)"
                ),
                {
                    "i": uuid7(), "t": tenant, "c": company, "code": prefix + code,
                    "days": days, "gone": deleted,
                },
            )  # fmt: skip


async def test_old_contacts_survive_up_and_down(clean_db: AsyncEngine) -> None:
    await _migrate(clean_db, command.upgrade, "0036")
    async with clean_db.begin() as conn:
        await _seed(conn)
        before = await _contacts(conn)

    await _migrate(clean_db, command.upgrade, "head")
    async with clean_db.connect() as conn:
        assert await _contacts(conn) == before
        links = await conn.execute(
            text(
                "SELECT c.code, t.code, t.name, t.days FROM contacts c LEFT JOIN "
                "contacts_payment_terms t ON t.id = c.payment_term_id AND "
                "t.tenant_id = c.tenant_id ORDER BY c.code"
            )
        )
        expected = []
        for prefix in "AB":
            month = ("TEMPO-30", "30 hari", 30)
            expected += [(f"{prefix}1", *month), (f"{prefix}2", *month)]
            expected += [(f"{prefix}3", "TEMPO-0", "0 hari", 0)]
            expected += [(f"{prefix}{n}", None, None, None) for n in "45"]
        assert [tuple(r) for r in links.all()] == expected
        assert await conn.scalar(text("SELECT count(*) FROM contacts_payment_terms")) == 4
        forced = "SELECT relforcerowsecurity FROM pg_class WHERE relname = 'contacts'"
        assert await conn.scalar(text(forced))

    async with clean_db.begin() as conn:
        await conn.execute(text("UPDATE contacts SET kind = 'both' WHERE code = 'A1'"))
    with pytest.raises(RuntimeError, match="both"):
        await _migrate(clean_db, command.downgrade, "0036")
    async with clean_db.begin() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM contacts_payment_terms")) == 4
        await conn.execute(text("UPDATE contacts SET kind = 'supplier' WHERE code = 'A1'"))

    await _migrate(clean_db, command.downgrade, "0036")
    async with clean_db.connect() as conn:
        assert await _contacts(conn) == before
    await _migrate(clean_db, command.upgrade, "head")
    async with clean_db.connect() as conn:
        assert await _contacts(conn) == before


async def test_offline_sql_fills_the_same_terms(clean_db: AsyncEngine) -> None:
    """#445: `alembic upgrade --sql` menuliskan pengisian termin, bukan melewatinya diam-diam."""
    await _migrate(clean_db, command.upgrade, "0036")
    async with clean_db.begin() as conn:
        await _seed(conn)

    config = Config(output_buffer=io.StringIO())
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.cmd_opts = Namespace(x=[f"db_url={clean_db.url.render_as_string(False)}"])
    command.upgrade(config, "0036:0037", sql=True)
    script = config.output_buffer.getvalue()
    assert "INSERT INTO contacts_payment_terms" in script

    async with clean_db.connect() as conn:
        raw = await conn.get_raw_connection()
        await raw.driver_connection.execute(script)  # type: ignore[union-attr]
    async with clean_db.connect() as conn:
        assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == "0037"
        assert await conn.scalar(text("SELECT count(*) FROM contacts_payment_terms")) == 4
        linked = "SELECT count(*) FROM contacts WHERE payment_term_id IS NOT NULL"
        assert await conn.scalar(text(linked)) == 6
        ids = "SELECT count(*) FROM contacts_payment_terms WHERE substring(id::text, 15, 1) = '7'"
        assert await conn.scalar(text(ids)) == 4
