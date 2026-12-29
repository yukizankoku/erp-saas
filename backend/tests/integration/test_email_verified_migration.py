"""Migrasi 0024: akun lama dianggap terbukti, kecuali yang lahir dari tautan undangan salinan."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from tests.integration.test_audit_migration import _config, _exists, clean_db  # noqa: F401


def _run(connection: Connection, fn: Any, *args: Any) -> None:
    fn(_config(connection), *args)


async def _seed(conn: AsyncConnection) -> dict[str, UUID]:
    tenant = uuid4()
    users = {name: uuid4() for name in ("plain", "by_email", "by_link", "older")}
    await conn.execute(
        text("INSERT INTO tenants (id, name, slug) VALUES (:t, 'T', 't')"), {"t": tenant}
    )
    now = datetime.now(UTC)
    for name, user in users.items():
        # `older` sudah punya akun sebelum diundang: tautan tidak membuat akunnya.
        created = now - timedelta(days=1) if name == "older" else now
        await conn.execute(
            text("INSERT INTO users (id, email, created_at) VALUES (:u, :e, :c)"),
            {"u": user, "e": f"{name}@example.com", "c": created},
        )
    for name, via in (("by_email", "email"), ("by_link", "link"), ("older", "link")):
        member = uuid4()
        await conn.execute(
            text(
                "INSERT INTO iam_memberships (id, tenant_id, user_id, status, scope_all) "
                "VALUES (:m, :t, :u, 'active', true)"
            ),
            {"m": member, "t": tenant, "u": users[name]},
        )
        await conn.execute(
            text(
                "INSERT INTO iam_invitations (id, tenant_id, membership_id, email, created_at,"
                " accepted_at, accepted_via) VALUES (:i, :t, :m, :e, :c, now(), :v)"
            ),
            {"i": uuid4(), "t": tenant, "m": member, "e": f"{name}@example.com", "v": via,
             "c": now - timedelta(hours=1)},
        )  # fmt: skip
    return users


async def _assert_backfilled(conn: AsyncConnection, users: dict[str, UUID]) -> None:
    unproven = await conn.scalars(text("SELECT id FROM users WHERE email_verified_at IS NULL"))
    assert list(unproven) == [users["by_link"]]
    forced = (
        "SELECT bool_and(relrowsecurity AND relforcerowsecurity) FROM pg_class "
        "WHERE relname IN ('iam_memberships', 'iam_invitations')"
    )
    assert await conn.scalar(text(forced)) is True


async def test_backfill_skips_accounts_created_from_a_copied_link(
    clean_db: AsyncEngine,  # noqa: F811
) -> None:
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "0023")
        users = await _seed(conn)
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "0024")
        await _assert_backfilled(conn, users)
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.downgrade, "0023")
        column = (
            "SELECT count(*) > 0 FROM information_schema.columns "
            "WHERE table_name = 'users' AND column_name = 'email_verified_at'"
        )
        assert not await _exists(conn, column)
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "head")
        await conn.run_sync(_run, command.check)


async def test_backfill_sees_invitations_as_a_table_owner_without_bypassrls(
    clean_db: AsyncEngine,  # noqa: F811
) -> None:
    """Owner Neon bukan superuser: FORCE RLS akan menyembunyikan undangan dari backfill."""
    role = f"mig_owner_{uuid4().hex[:12]}"
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "0023")
        users = await _seed(conn)
    # Satu transaksi yang di-rollback: role uji (cluster-wide) ikut batal.
    async with clean_db.connect() as conn, conn.begin() as tx:
        await conn.execute(text(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS"))
        await conn.execute(text(f"GRANT USAGE, CREATE ON SCHEMA public TO {role}"))
        for table in ("users", "iam_memberships", "iam_invitations", "alembic_version"):
            await conn.execute(text(f"ALTER TABLE {table} OWNER TO {role}"))
        await conn.execute(text(f"SET LOCAL ROLE {role}"))
        assert await conn.scalar(text("SELECT count(*) FROM iam_invitations")) == 0  # RLS aktif
        await conn.run_sync(_run, command.upgrade, "0024")
        await _assert_backfilled(conn, users)
        await tx.rollback()
