"""Migrasi 0023 pada database bersih: up, down ke 0022 dengan undangan menunggu, lalu up lagi."""

from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.test_audit_migration import _config, _exists, clean_db  # noqa: F401

INSERT = (
    "INSERT INTO iam_memberships (id, tenant_id, user_id, status, scope_all) "
    "VALUES (:i, :t, :u, :s, true)"
)


async def test_up_down_up_with_pending_invitation(clean_db: AsyncEngine) -> None:  # noqa: F811
    def run(connection: Connection, fn: Any, *args: Any) -> None:
        fn(_config(connection), *args)

    tenant, user, member, invited, role = (uuid4() for _ in range(5))
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        await conn.run_sync(run, command.check)
        rls = "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE relname = :t"
        assert await conn.scalar(text(rls), {"t": "iam_invitations"})
        await conn.execute(
            text("INSERT INTO tenants (id, name, status) VALUES (:t, 'T', 'active')"), {"t": tenant}
        )
        await conn.execute(
            text("INSERT INTO users (id, email, full_name) VALUES (:u, 'a@example.com', 'A')"),
            {"u": user},
        )
        rows = [
            {"i": member, "t": tenant, "u": user, "s": "active"},
            {"i": invited, "t": tenant, "u": None, "s": "invited"},
        ]
        await conn.execute(text(INSERT), rows)
        await conn.execute(
            text("INSERT INTO iam_roles (id, tenant_id, name) VALUES (:i, :t, 'R')"),
            {"i": role, "t": tenant},
        )
        await conn.execute(
            text(
                "INSERT INTO iam_membership_roles (id, tenant_id, membership_id, role_id) "
                "VALUES (:i, :t, :m, :r)"
            ),
            {"i": uuid4(), "t": tenant, "m": invited, "r": role},
        )
        await conn.execute(
            text(
                "INSERT INTO iam_invitations (id, tenant_id, membership_id, email) "
                "VALUES (:i, :t, :m, 'b@example.com')"
            ),
            {"i": uuid4(), "t": tenant, "m": invited},
        )
        # user kosong hanya untuk undangan, dan undangan tidak pernah punya user
        for user_id, status in ((None, "active"), (user, "invited")):
            with pytest.raises(IntegrityError, match="invited_without_user"):
                async with conn.begin_nested():
                    values = {"i": uuid4(), "t": tenant, "u": user_id, "s": status}
                    await conn.execute(text(INSERT), values)
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.downgrade, "0022")
        assert not await _exists(conn, "SELECT to_regclass('public.iam_invitations') IS NOT NULL")
        left = await conn.scalars(text("SELECT id FROM iam_memberships"))
        assert list(left) == [member]
        assert await conn.scalar(text("SELECT count(*) FROM iam_membership_roles")) == 0
        assert await conn.scalar(text(rls), {"t": "iam_memberships"})
    async with clean_db.begin() as conn:
        await conn.run_sync(run, command.upgrade, "head")
        await conn.run_sync(run, command.check)
