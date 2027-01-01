"""Hak DELETE `app_runtime` (#408): migrasi 0033 dan skrip provisioning, pada database bersih."""

from typing import Any

import pytest
from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.framework.recycle import recyclable_models
from tests.integration.test_audit_migration import ROLE, _config, clean_db  # noqa: F401
from tests.integration.test_org import _provision_blocks

IAM = {
    "iam_invitations", "iam_membership_roles", "iam_membership_scopes", "iam_memberships",
    "iam_roles",
}  # fmt: skip
# Selain data yang bisa di-purge dari Recycle Bin: pembatas laju dan pendaftaran yang dipangkas,
# foto profil dan tampilan tersimpan yang memang dihapus pemiliknya.
OTHERS = {"auth_signups", "auth_throttles", "saved_views", "user_photos"}
BULK = (
    f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "
    f"{ROLE}"
)


def _run(connection: Connection, fn: Any, *args: Any) -> None:
    fn(_config(connection), *args)


async def _allowed(conn: AsyncConnection, privilege: str) -> set[str]:
    rows = await conn.scalars(
        text(
            "SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace "
            "AND c.relkind IN ('r', 'p') AND NOT c.relispartition "
            "AND has_table_privilege(:r, c.oid, :p)"
        ),
        {"r": ROLE, "p": privilege},
    )
    return set(rows)


async def test_runtime_role_deletes_only_what_the_app_really_deletes(
    clean_db: AsyncEngine,  # noqa: F811
) -> None:
    """Tabel baru yang muncul di sini: cabut haknya, atau tulis di `OTHERS` alasan ia perlu."""
    async with clean_db.begin() as conn:
        await conn.execute(text(BULK))  # seperti di produksi: tabel baru otomatis dapat DELETE
        await conn.run_sync(_run, command.upgrade, "0032")
        assert await _allowed(conn, "DELETE") >= IAM
        await conn.run_sync(_run, command.upgrade, "head")
        assert not await _allowed(conn, "DELETE") & IAM
        for privilege in ("SELECT", "INSERT", "UPDATE"):
            assert await _allowed(conn, privilege) >= IAM, privilege
        # Skrip provisioning memberi hak ke semua tabel, lalu bloknya harus mencabut lagi.
        await conn.execute(
            text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {ROLE}")
        )
        for block in _provision_blocks():
            await conn.execute(text(block))
        real = await _allowed(conn, "SELECT")  # tanpa model yang hanya ada di suite uji
        # Yang dikecualikan dari purge (retensi legal) tidak pernah dihapus, jadi tanpa DELETE.
        purged = {n for n, m in recyclable_models().items() if not hasattr(m, "__purge_exempt__")}
        assert await _allowed(conn, "DELETE") == (purged & real) | OTHERS
        assert await _allowed(conn, "TRUNCATE") == set()
        with pytest.raises(DBAPIError, match="permission denied"):
            async with conn.begin_nested():
                await conn.execute(text(f"SET LOCAL ROLE {ROLE}"))
                await conn.execute(text("DELETE FROM iam_membership_scopes"))
        await conn.run_sync(_run, command.downgrade, "0032")
        assert await _allowed(conn, "DELETE") >= IAM
