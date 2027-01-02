"""Migrasi 0020 & 0022: role Admin tenant lama disamakan dengan template (ADR 0020 Kep. PO 10)."""

import importlib.util
from types import ModuleType
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.iam.admin_sync import grant_to_admin_roles
from app.core.ids import uuid7
from app.modules.generated import GENERATED_MODULES
from app.modules.iam.templates import TEMPLATES
from app.modules.registry import registry  # memuat semua deklarasi permission
from tests.integration.conftest import BACKEND_DIR
from tests.integration.test_audit_migration import ROLE, _config, clean_db  # noqa: F401

PREVIOUS = "0013"


def _migration(name: str) -> ModuleType:
    path = BACKEND_DIR / f"migrations/versions/{name}.py"
    spec = importlib.util.spec_from_file_location(f"migration_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIGRATION = _migration("20261226_0020_sync_admin_template_permissions")
IMPORT = _migration("20261228_0022_admin_import_permissions")
ATTACHMENTS = _migration("20261230_0029_attachment_delete")
JOURNALS = _migration("20270102_0041_module_accounting_journal_api")
CODES: tuple[str, ...] = MIGRATION.ADMIN_PERMISSIONS
# Ada di migrasi lama, tetapi sudah dilepas: notifikasi terbuka bagi setiap anggota (#377).
RETIRED = {"core.notifications.view", "core.notifications.edit"}


def test_frozen_lists_cover_the_admin_template() -> None:
    """Izin yang terdaftar sesudahnya butuh migrasi sinkronisasi baru (lihat docstring 0020)."""
    admin = next(t for t in TEMPLATES if t.key == "admin")
    lists = (CODES, IMPORT.ADMIN_PERMISSIONS, ATTACHMENTS.ADMIN_PERMISSIONS)
    for codes in lists:
        assert list(codes) == sorted(set(codes))
        assert not any(code.endswith(".purge") for code in codes)
    # Modul hasil generate membawa sinkronisasinya sendiri di migrasi modulnya (ADR 0021).
    by_hand = {c for c in admin.expand(registry) if c.split(".")[0] not in GENERATED_MODULES}
    assert {code for codes in lists for code in codes} - RETIRED == by_hand
    assert not RETIRED & registry.codes()


def test_every_module_migration_syncs_the_admin_role() -> None:
    """Izin yang ditambah ke modul hasil generate butuh migrasi `*_module_<modul>*`."""
    admin = next(t for t in TEMPLATES if t.key == "admin")
    versions = BACKEND_DIR / "migrations/versions"
    files = [f for m in GENERATED_MODULES for f in versions.glob(f"*_module_{m}*.py")]
    granted = {c for f in files for c in _migration(f.stem).ADMIN_PERMISSIONS}
    generated = {c for c in admin.expand(registry) if c.split(".")[0] in GENERATED_MODULES}
    assert granted == generated


def _run(connection: Connection, fn: Any, *args: Any) -> None:
    fn(_config(connection), *args)


async def _role(conn: AsyncConnection, role_id: UUID) -> tuple[list[str], int]:
    row = (
        await conn.execute(
            text("SELECT permissions, version FROM iam_roles WHERE id = :i"), {"i": role_id}
        )
    ).one()
    return list(row.permissions), row.version


async def _seed(conn: AsyncConnection) -> dict[str, UUID]:
    tenant = uuid7()
    ids = {k: uuid7() for k in ("admin", "admin_deleted", "custom", "owner", "full")}
    await conn.execute(
        text("INSERT INTO tenants (id, name, slug) VALUES (:t, 'T', :s)"),
        {"t": tenant, "s": f"t-{tenant.hex}"},
    )
    rows = [
        (ids["admin"], "Admin", "admin", False, ["org.company.view", "zz.legacy.view"], False),
        (ids["admin_deleted"], "Admin lama", "admin", False, ["org.company.view"], True),
        (ids["custom"], "Custom", None, False, ["org.company.view"], False),
        (ids["owner"], "Owner", "owner", True, [], False),
    ]
    for role_id, name, key, grants_all, perms, deleted in rows:
        await conn.execute(
            text(
                "INSERT INTO iam_roles (id, tenant_id, name, template_key, grants_all, "
                "permissions, deleted_at) VALUES (:i, :t, :n, :k, :g, :p, "
                "CASE WHEN :d THEN now() END)"
            ),
            {
                "i": role_id,
                "t": tenant,
                "n": name,
                "k": key,
                "g": grants_all,
                "p": perms,
                "d": deleted,
            },
        )
    # Tenant kedua dengan Admin yang sudah lengkap: tidak disentuh (version tetap).
    tenant2 = uuid7()
    await conn.execute(
        text("INSERT INTO tenants (id, name, slug) VALUES (:t, 'T2', :s)"),
        {"t": tenant2, "s": f"t-{tenant2.hex}"},
    )
    await conn.execute(
        text(
            "INSERT INTO iam_roles (id, tenant_id, name, template_key, permissions) "
            "VALUES (:i, :t, 'Admin', 'admin', :p)"
        ),
        {"i": ids["full"], "t": tenant2, "p": list(CODES)},
    )
    return ids


async def test_adds_missing_admin_permissions_only(clean_db: AsyncEngine) -> None:  # noqa: F811
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, PREVIOUS)
        ids = await _seed(conn)
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "0020")

    async with clean_db.connect() as conn:
        perms, version = await _role(conn, ids["admin"])
        # Ditambah, tidak pernah dicabut (izin lama di luar template tetap ada).
        assert perms == sorted({"org.company.view", "zz.legacy.view", *CODES})
        assert version == 2
        assert await _role(conn, ids["admin_deleted"]) == (["org.company.view"], 1)
        assert await _role(conn, ids["custom"]) == (["org.company.view"], 1)
        assert await _role(conn, ids["owner"]) == ([], 1)
        assert await _role(conn, ids["full"]) == (list(CODES), 1)
        assert await conn.scalar(text("SELECT current_setting('app.tenant_id', true)")) in (
            "",
            None,
        )
        events = (
            await conn.execute(
                text(
                    "SELECT event_type, user_id, details FROM security_events "
                    "WHERE details->>'source' = 'migration:0020'"
                )
            )
        ).all()
        assert len(events) == 1  # hanya role Admin tenant pertama yang berubah
        event_type, user_id, details = events[0]
        assert (event_type, user_id, details["role_id"]) == (
            "iam.role.permissions_changed",
            None,
            str(ids["admin"]),
        )
        assert details["added"] == sorted(set(CODES) - {"org.company.view"})

    # Downgrade tidak mencabut; upgrade ulang idempoten (version tidak naik lagi).
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.downgrade, PREVIOUS)
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "0020")
    async with clean_db.connect() as conn:
        assert await _role(conn, ids["admin"]) == (perms, 2)
        count = "SELECT count(*) FROM security_events WHERE details->>'source' = 'migration:0020'"
        assert await conn.scalar(text(count)) == 1


async def test_sync_respects_rls_for_non_bypass_role(clean_db: AsyncEngine) -> None:  # noqa: F811
    """Owner Neon bukan BYPASSRLS: SQL yang sama di bawah role tanpa bypass tetap memperbarui."""
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, PREVIOUS)
        ids = await _seed(conn)
    role = f"mig_rls_{uuid7().hex[:12]}"
    # Satu transaksi yang di-rollback: role uji (cluster-wide) ikut batal.
    async with clean_db.connect() as conn, conn.begin() as tx:
        await conn.execute(text(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS"))
        await conn.execute(text(f"GRANT SELECT ON tenants TO {role}"))
        await conn.execute(text(f"GRANT SELECT, UPDATE ON iam_roles TO {role}"))
        await conn.execute(text(f"GRANT INSERT ON security_events TO {role}"))
        await conn.execute(text(f"SET LOCAL ROLE {role}"))
        assert await conn.scalar(text("SELECT count(*) FROM iam_roles")) == 0  # RLS aktif
        assert await conn.run_sync(MIGRATION.sync, CODES) == 1
        await conn.execute(text("RESET ROLE"))
        perms, version = await _role(conn, ids["admin"])
        assert version == 2 and set(CODES) <= set(perms)
        await tx.rollback()


async def test_import_permissions_reach_existing_admin_roles(
    clean_db: AsyncEngine,  # noqa: F811
) -> None:
    new = set(IMPORT.ADMIN_PERMISSIONS)
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "0021")
        ids = await _seed(conn)
    for _ in range(2):  # upgrade ulang idempoten
        async with clean_db.begin() as conn:
            await conn.run_sync(_run, command.upgrade, "0022")
        async with clean_db.connect() as conn:
            perms, version = await _role(conn, ids["admin"])
            assert (set(perms), version) == ({"org.company.view", "zz.legacy.view", *new}, 2)
            assert await _role(conn, ids["full"]) == (sorted({*CODES, *new}), 2)
            for untouched in ("admin_deleted", "custom"):
                assert await _role(conn, ids[untouched]) == (["org.company.view"], 1)
            assert await _role(conn, ids["owner"]) == ([], 1)
            added = await conn.scalars(
                text(
                    "SELECT details->'added' FROM security_events "
                    "WHERE details->>'source' = 'migration:0022'"
                )
            )
            assert [set(a) for a in added] == [new, new]
        async with clean_db.begin() as conn:
            await conn.run_sync(_run, command.downgrade, "0021")


async def test_journal_permissions_reach_existing_admin_roles(
    clean_db: AsyncEngine,  # noqa: F811
) -> None:
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "0040")
        ids = await _seed(conn)
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "0041")
    async with clean_db.connect() as conn:
        perms, _ = await _role(conn, ids["admin"])
        assert set(JOURNALS.ADMIN_PERMISSIONS) <= set(perms)
        for untouched in ("admin_deleted", "custom", "owner"):
            assert (await _role(conn, ids[untouched]))[1] == 1
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.downgrade, "0040")


async def test_module_migrations_grant_to_admin_only(clean_db: AsyncEngine) -> None:  # noqa: F811
    async with clean_db.begin() as conn:
        await conn.run_sync(_run, command.upgrade, "head")
        ids = await _seed(conn)
        codes = ("contacts.contact.view", "contacts.contact.edit")
        for expected in (2, 0):  # kedua Admin aktif; ulangan tidak mengubah apa pun
            changed = await conn.run_sync(grant_to_admin_roles, codes, source="migration:test")
            assert changed == expected
        perms, version = await _role(conn, ids["admin"])
        assert perms == sorted({"org.company.view", "zz.legacy.view", *codes})
        assert version == 2
        for untouched in ("admin_deleted", "custom", "owner"):
            assert (await _role(conn, ids[untouched]))[1] == 1
        events = "SELECT count(*) FROM security_events WHERE details->>'source' = 'migration:test'"
        assert await conn.scalar(text(events)) == 2
        with pytest.raises(ValueError, match="purge"):
            await conn.run_sync(grant_to_admin_roles, ["contacts.contact.purge"], source="x")
