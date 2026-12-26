"""Meta-test skema: setiap tabel ber-`tenant_id` wajib terlindungi RLS (ADR 0004 §5, §8).

Dijalankan pada skema hasil `alembic upgrade head` (dijalankan fixture di database uji, lewat
koneksi test — bukan URL dari settings). Selama belum ada tabel bisnis, daftar pelanggaran kosong;
test kontrol negatif/positif membuktikan pemeriksaannya benar-benar bekerja.
"""

from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.db import Base
from app.core.tenancy.rls import POLICY_NAME, TENANT_PREDICATE, TENANT_SETTING, tenant_rls_sql

BACKEND_DIR = Path(__file__).resolve().parents[2]

# Bentuk deparse PostgreSQL (`pg_policies.qual` / `with_check`) dari `rls.TENANT_PREDICATE`.
# Dibandingkan persis: pola LIKE meloloskan policy longgar seperti `(<predikat>) OR true`.
EXPECTED_POLICY_EXPR = (
    "(tenant_id = (NULLIF(current_setting('app.tenant_id'::text, true), ''::text))::uuid)"
)

# Satu-satunya policy permissive tambahan yang diizinkan (ADR 0008 §4, #3B): SELECT-only pada
# `iam_memberships`, membuka hanya baris milik user pada GUC `app.self_user_id` (persis).
SELF_POLICY = "self_membership_select"
SELF_TABLE = "iam_memberships"
EXPECTED_SELF_EXPR = (
    "(user_id = (NULLIF(current_setting('app.self_user_id'::text, true), ''::text))::uuid)"
)

# Tabel GLOBAL/platform yang berkunci `tenant_id` tetapi sengaja tanpa RLS (ADR 0020 §3): kontrak
# platform, bukan data tenant; runtime hanya SELECT (diuji di test_tenant_plans), service membaca
# `WHERE tenant_id = require_tenant_id()`. Syarat tetap diperiksa: PK persis `(tenant_id)` dan FK ke
# `tenants` — satu baris per tenant, bukan tabel bisnis yang lupa diberi RLS.
GLOBAL_TENANT_KEYED = frozenset({"public.tenant_plans"})

GLOBAL_SHAPE_SQL = text(
    r"""
    SELECT EXISTS (
             SELECT 1 FROM pg_constraint k
             WHERE k.conrelid = to_regclass(:t) AND k.contype = 'p'
               AND k.conkey = ARRAY[(SELECT a.attnum FROM pg_attribute a
                                     WHERE a.attrelid = to_regclass(:t)
                                       AND a.attname = 'tenant_id')]
           )
       AND EXISTS (
             SELECT 1 FROM pg_constraint k
             WHERE k.conrelid = to_regclass(:t) AND k.contype = 'f'
               AND k.confrelid = 'public.tenants'::regclass
               AND k.conkey = ARRAY[(SELECT a.attnum FROM pg_attribute a
                                     WHERE a.attrelid = to_regclass(:t)
                                       AND a.attname = 'tenant_id')]
           )
    """
)

# Satu baris per tabel biasa/partisi yang punya kolom tenant_id di skema non-sistem.
AUDIT_SQL = text(
    r"""
    SELECT n.nspname AS schema,
           c.relname AS table,
           c.relrowsecurity AS rls_enabled,
           c.relforcerowsecurity AS rls_forced,
           EXISTS (
             SELECT 1 FROM pg_policies p
             WHERE p.schemaname = n.nspname
               AND p.tablename = c.relname
               AND p.policyname = :policy
               AND p.permissive = 'PERMISSIVE'
               AND p.cmd = 'ALL'
               AND p.roles = '{public}'::name[]
               AND p.qual = :expected
               AND p.with_check = :expected
           ) AS has_tenant_policy,
           ARRAY(
             SELECT p.polname::text FROM pg_policy p
             WHERE p.polrelid = c.oid AND p.polpermissive AND p.polname <> :policy
               AND NOT (
                 c.relname = :self_table AND p.polname = :self_policy AND p.polcmd = 'r'
                 AND p.polroles = '{0}'::oid[] AND p.polwithcheck IS NULL
                 AND pg_get_expr(p.polqual, p.polrelid) = :self_expected
               )
             ORDER BY 1
           ) AS other_permissive_policies,
           EXISTS (
             SELECT 1 FROM pg_index i
             WHERE i.indrelid = c.oid AND i.indkey[0] = a.attnum
           ) AS has_tenant_index
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_attribute a
      ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND a.attnum > 0 AND NOT a.attisdropped
    WHERE c.relkind IN ('r', 'p')
      AND n.nspname <> 'information_schema'
      AND n.nspname NOT LIKE 'pg\_%'
    ORDER BY 1, 2
    """
)


async def audit_tenant_tables(conn: AsyncConnection) -> tuple[list[str], list[str]]:
    """Kembalikan (tabel yang diperiksa, daftar pelanggaran)."""
    params = {
        "policy": POLICY_NAME,
        "expected": EXPECTED_POLICY_EXPR,
        "self_table": SELF_TABLE,
        "self_policy": SELF_POLICY,
        "self_expected": EXPECTED_SELF_EXPR,
    }
    rows = (await conn.execute(AUDIT_SQL, params)).mappings().all()
    checked: list[str] = []
    problems: list[str] = []
    for row in rows:
        name = f"{row['schema']}.{row['table']}"
        checked.append(name)
        if name in GLOBAL_TENANT_KEYED:
            if not await conn.scalar(GLOBAL_SHAPE_SQL, {"t": name}):
                problems.append(f"{name}: tabel global wajib PK (tenant_id) + FK ke tenants")
            continue
        if not row["rls_enabled"]:
            problems.append(f"{name}: RLS tidak aktif")
        if not row["rls_forced"]:
            problems.append(f"{name}: RLS tidak FORCE")
        if not row["has_tenant_policy"]:
            problems.append(f"{name}: policy {POLICY_NAME} tidak ada / tidak sesuai")
        if row["other_permissive_policies"]:
            problems.append(
                f"{name}: policy permissive lain melonggarkan isolasi "
                f"{row['other_permissive_policies']}"
            )
        if not row["has_tenant_index"]:
            problems.append(f"{name}: tidak ada indeks berawalan tenant_id")
    return checked, problems


async def test_audit_rejects_policy_that_only_resembles_tenant_predicate(
    admin_engine: AsyncEngine,
) -> None:
    """Policy longgar yang memuat predikat tenant (mis. `... OR true`) tidak boleh lolos."""
    loose = {
        # USING & WITH CHECK sama-sama dilonggarkan.
        "meta_probe_or_true": (f"({TENANT_PREDICATE}) OR true", f"({TENANT_PREDICATE}) OR true"),
        # Hanya WITH CHECK yang longgar → INSERT/UPDATE ke tenant lain.
        "meta_probe_check_or": (TENANT_PREDICATE, f"({TENANT_PREDICATE}) OR tenant_id IS NOT NULL"),
        # Nama setting lain yang diawali `app.tenant_id`.
        "meta_probe_other_guc": (
            TENANT_PREDICATE.replace(TENANT_SETTING, f"{TENANT_SETTING}_x"),
            TENANT_PREDICATE.replace(TENANT_SETTING, f"{TENANT_SETTING}_x"),
        ),
    }
    async with admin_engine.connect() as conn:
        for table, (using, check) in loose.items():
            await conn.execute(
                text(f"CREATE TABLE {table} (id uuid PRIMARY KEY, tenant_id uuid NOT NULL)")
            )
            await conn.execute(text(f"CREATE INDEX ix_{table} ON {table} (tenant_id)"))
            await conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
            await conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
            await conn.execute(
                text(f"CREATE POLICY {POLICY_NAME} ON {table} USING ({using}) WITH CHECK ({check})")
            )
        checked, problems = await audit_tenant_tables(conn)
        await conn.rollback()

    for table in loose:
        assert f"public.{table}" in checked
        assert [p for p in problems if p.startswith(f"public.{table}:")] == [
            f"public.{table}: policy {POLICY_NAME} tidak ada / tidak sesuai"
        ]


async def test_audit_only_allows_the_exact_self_membership_policy(
    admin_engine: AsyncEngine,
) -> None:
    """Policy tambahan di `iam_memberships` yang bentuknya berbeda (atau di tabel lain) ditandai."""
    using = "user_id = NULLIF(current_setting('app.self_user_id', true), '')::uuid"
    async with admin_engine.connect() as conn:
        for table in ("self_probe_a", "self_probe_b"):
            await conn.execute(
                text(f"CREATE TABLE {table} (id uuid PRIMARY KEY, tenant_id uuid, user_id uuid)")
            )
            await conn.execute(text(f"CREATE INDEX ix_{table} ON {table} (tenant_id)"))
            for statement in tenant_rls_sql(table):
                await conn.execute(text(statement))
        # Policy yang sama persis tetapi di tabel selain `iam_memberships` → ditandai.
        await conn.execute(
            text(f"CREATE POLICY {SELF_POLICY} ON self_probe_a FOR SELECT USING ({using})")
        )
        # Nama benar tetapi cakupan FOR ALL di tabel lain → ditandai juga.
        await conn.execute(text(f"CREATE POLICY {SELF_POLICY} ON self_probe_b USING ({using})"))
        _, problems = await audit_tenant_tables(conn)
        await conn.rollback()
    for table in ("self_probe_a", "self_probe_b"):
        assert any(p.startswith(f"public.{table}: policy permissive lain") for p in problems)


def _alembic_config(connection: Connection) -> Config:
    # Tanpa file ini: env.py tidak memanggil fileConfig (logging pytest tetap utuh).
    config = Config()
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.attributes["connection"] = connection
    return config


@pytest.fixture
async def migrated_head(admin_engine: AsyncEngine) -> str | None:
    """Jalankan `alembic upgrade head` pada database uji; kembalikan revisi head."""

    def upgrade(connection: Connection) -> Any:
        config = _alembic_config(connection)
        command.upgrade(config, "head")
        return ScriptDirectory.from_config(config).get_current_head()

    async with admin_engine.begin() as conn:
        head: str | None = await conn.run_sync(upgrade)
    return head


async def test_only_one_policy_references_self_user_guc(
    admin_engine: AsyncEngine, migrated_head: str | None
) -> None:
    """Penjaga utama GUC `app.self_user_id`: pemindai string bisa diakali, pg_policy tidak."""
    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT c.relname, p.polname FROM pg_policy p "
                    "JOIN pg_class c ON c.oid = p.polrelid "
                    "WHERE pg_get_expr(p.polqual, p.polrelid) LIKE '%app.self_user_id%' "
                    "OR pg_get_expr(p.polwithcheck, p.polrelid) LIKE '%app.self_user_id%'"
                )
            )
        ).all()
    assert [tuple(r) for r in rows] == [(SELF_TABLE, SELF_POLICY)]


async def test_self_membership_policy_is_exact_after_migrations(
    admin_engine: AsyncEngine, migrated_head: str | None
) -> None:
    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT cmd, permissive, roles::text, qual, with_check FROM pg_policies "
                    "WHERE tablename = :t AND policyname = :p"
                ),
                {"t": SELF_TABLE, "p": SELF_POLICY},
            )
        ).all()
    assert [tuple(r) for r in rows] == [
        ("SELECT", "PERMISSIVE", "{public}", EXPECTED_SELF_EXPR, None)
    ]


async def test_every_tenant_table_after_migrations_is_protected(
    admin_engine: AsyncEngine, migrated_head: str | None
) -> None:
    async with admin_engine.connect() as conn:
        current = await conn.scalar(text("SELECT version_num FROM alembic_version"))
        checked, problems = await audit_tenant_tables(conn)
    assert current == migrated_head  # benar-benar memeriksa skema hasil migrasi terbaru
    assert problems == []

    # Setiap model ber-tenant_id yang terdaftar harus ada di skema hasil migrasi (dan diperiksa).
    model_tables = {
        f"{t.schema or 'public'}.{t.name}"
        for t in Base.metadata.tables.values()
        if "tenant_id" in t.c
    }
    assert model_tables <= set(checked)


TENANT_FK_SQL = text(
    r"""
    SELECT c.relname AS tbl,
           EXISTS (
             SELECT 1 FROM pg_constraint u
             WHERE u.conrelid = c.oid AND u.contype IN ('u', 'p')
               AND (SELECT array_agg(a.attname::text ORDER BY a.attname)
                    FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attnum = ANY (u.conkey))
                   = ARRAY['id', 'tenant_id']
           ) AS has_tenant_unique
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_attribute t
      ON t.attrelid = c.oid AND t.attname = 'tenant_id' AND t.attnum > 0 AND NOT t.attisdropped
    WHERE c.relkind IN ('r', 'p') AND n.nspname = 'public'
      -- Log audit berpartisi: unique wajib memuat kunci partisi; tak ada FK ke sana (ADR 0010)
      AND c.relname <> 'audit_log' AND NOT c.relispartition
      -- Tabel global berkunci tenant (PK = tenant_id, ADR 0020 §3): tak punya kolom id
      AND c.relname <> 'tenant_plans'
    ORDER BY 1
    """
)

# FK menuju tabel ber-tenant_id yang tidak memuat tenant_id di kedua sisi.
NON_COMPOSITE_FK_SQL = text(
    r"""
    SELECT c.relname AS tbl, k.conname AS fk
    FROM pg_constraint k
    JOIN pg_class c ON c.oid = k.conrelid
    JOIN pg_class r ON r.oid = k.confrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE k.contype = 'f' AND n.nspname = 'public'
      AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = r.oid
                  AND a.attname = 'tenant_id' AND a.attnum > 0 AND NOT a.attisdropped)
      AND NOT (
        (SELECT a.attnum FROM pg_attribute a
         WHERE a.attrelid = r.oid AND a.attname = 'tenant_id') = ANY (k.confkey)
        AND (SELECT a.attnum FROM pg_attribute a
             WHERE a.attrelid = c.oid AND a.attname = 'tenant_id') = ANY (k.conkey)
        AND cardinality(k.conkey) >= 2
        AND array_position(k.conkey, (SELECT a.attnum FROM pg_attribute a
             WHERE a.attrelid = c.oid AND a.attname = 'tenant_id'))
          = array_position(k.confkey, (SELECT a.attnum FROM pg_attribute a
             WHERE a.attrelid = r.oid AND a.attname = 'tenant_id'))
      )
    ORDER BY 1, 2
    """
)


async def audit_tenant_fks(conn: AsyncConnection) -> list[str]:
    problems = [
        f"{r['tbl']}: tidak ada UNIQUE (tenant_id, id)"
        for r in (await conn.execute(TENANT_FK_SQL)).mappings()
        if not r["has_tenant_unique"]
    ]
    problems += [
        f"{r['tbl']}: FK {r['fk']} bukan komposit tenant_id"
        for r in (await conn.execute(NON_COMPOSITE_FK_SQL)).mappings()
    ]
    return problems


async def test_tenant_tables_after_migrations_have_composite_fks(
    admin_engine: AsyncEngine, migrated_head: str | None
) -> None:
    """Berlaku pada skema hasil migrasi; kosong (vacuous) selama belum ada tabel bisnis."""
    async with admin_engine.connect() as conn:
        assert await audit_tenant_fks(conn) == []


async def test_fk_audit_flags_bad_tables(admin_engine: AsyncEngine) -> None:
    async with admin_engine.connect() as conn:
        await conn.execute(text("CREATE TABLE fkp_parent (id uuid PRIMARY KEY, tenant_id uuid)"))
        await conn.execute(
            text(
                "CREATE TABLE fkp_bad (id uuid PRIMARY KEY, tenant_id uuid, "
                "parent_id uuid REFERENCES fkp_parent (id))"
            )
        )
        problems = await audit_tenant_fks(conn)
        await conn.rollback()
    assert "fkp_parent: tidak ada UNIQUE (tenant_id, id)" in problems
    assert "fkp_bad: FK fkp_bad_parent_id_fkey bukan komposit tenant_id" in problems


async def test_fk_audit_flags_swapped_tenant_position(admin_engine: AsyncEngine) -> None:
    async with admin_engine.connect() as conn:
        await conn.execute(
            text(
                "CREATE TABLE fks_parent (id uuid, tenant_id uuid, "
                "UNIQUE (id, tenant_id), UNIQUE (tenant_id, id))"
            )
        )
        await conn.execute(
            text(
                "CREATE TABLE fks_ok (id uuid, tenant_id uuid, pid uuid, "
                "FOREIGN KEY (tenant_id, pid) REFERENCES fks_parent (tenant_id, id))"
            )
        )
        await conn.execute(
            text(
                "CREATE TABLE fks_swapped (id uuid, tenant_id uuid, pid uuid, "
                "FOREIGN KEY (tenant_id, pid) REFERENCES fks_parent (id, tenant_id))"
            )
        )
        problems = await audit_tenant_fks(conn)
        await conn.rollback()
    assert "fks_swapped: FK fks_swapped_tenant_id_pid_fkey bukan komposit tenant_id" in problems
    assert not [p for p in problems if p.startswith("fks_ok: FK")]


async def test_audit_flags_unprotected_tenant_table(admin_engine: AsyncEngine) -> None:
    async with admin_engine.connect() as conn:
        await conn.execute(
            text("CREATE TABLE meta_probe_bad (id uuid PRIMARY KEY, tenant_id uuid)")
        )
        await conn.execute(text("CREATE TABLE meta_probe_global (id uuid PRIMARY KEY, name text)"))
        await conn.execute(
            text("CREATE TABLE meta_probe_good (id uuid PRIMARY KEY, tenant_id uuid NOT NULL)")
        )
        await conn.execute(
            text("CREATE INDEX ix_meta_probe_good ON meta_probe_good (tenant_id, id)")
        )
        for statement in tenant_rls_sql("meta_probe_good"):
            await conn.execute(text(statement))
        # RLS aktif tetapi tanpa FORCE, indeks tenant_id bukan kolom pertama, dan policy longgar.
        await conn.execute(
            text("CREATE TABLE meta_probe_weak (id uuid PRIMARY KEY, tenant_id uuid NOT NULL)")
        )
        await conn.execute(
            text("CREATE INDEX ix_meta_probe_weak ON meta_probe_weak (id, tenant_id)")
        )
        await conn.execute(text("ALTER TABLE meta_probe_weak ENABLE ROW LEVEL SECURITY"))
        await conn.execute(text("CREATE POLICY tenant_isolation ON meta_probe_weak USING (true)"))
        await conn.execute(text("CREATE POLICY allow_all ON meta_probe_weak USING (true)"))

        checked, problems = await audit_tenant_tables(conn)
        await conn.rollback()

    assert "public.meta_probe_global" not in checked
    assert "public.meta_probe_good" in checked
    assert not [p for p in problems if p.startswith("public.meta_probe_good:")]
    assert sorted(p for p in problems if p.startswith("public.meta_probe_bad:")) == sorted(
        [
            "public.meta_probe_bad: RLS tidak aktif",
            "public.meta_probe_bad: RLS tidak FORCE",
            f"public.meta_probe_bad: policy {POLICY_NAME} tidak ada / tidak sesuai",
            "public.meta_probe_bad: tidak ada indeks berawalan tenant_id",
        ]
    )
    assert sorted(p for p in problems if p.startswith("public.meta_probe_weak:")) == sorted(
        [
            "public.meta_probe_weak: RLS tidak FORCE",
            f"public.meta_probe_weak: policy {POLICY_NAME} tidak ada / tidak sesuai",
            "public.meta_probe_weak: policy permissive lain melonggarkan isolasi ['allow_all']",
            "public.meta_probe_weak: tidak ada indeks berawalan tenant_id",
        ]
    )


async def test_audit_log_partitions_all_secured_and_ungranted(
    admin_engine: AsyncEngine, migrated_head: str | None
) -> None:
    """Setiap partisi `audit_log` (termasuk DEFAULT): RLS ENABLE+FORCE + policy tenant, dan
    `app_runtime` tanpa hak apa pun (akses hanya lewat induk; ADR 0010 §3)."""
    async with admin_engine.connect() as conn:
        parts = (
            await conn.execute(
                text(
                    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
                    "(SELECT count(*) FROM pg_policies p WHERE p.tablename = c.relname "
                    " AND p.policyname = :policy AND p.qual = :expected "
                    " AND p.with_check = :expected), "
                    "CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') "
                    "THEN has_table_privilege('app_runtime', c.oid, "
                    " 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER') "
                    "ELSE false END "
                    "FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                    "WHERE i.inhparent = 'audit_log'::regclass ORDER BY 1"
                ),
                {"policy": POLICY_NAME, "expected": EXPECTED_POLICY_EXPR},
            )
        ).all()
    names = [r[0] for r in parts]
    assert "audit_log_default" in names and len(names) >= 26
    assert [r[0] for r in parts if tuple(r[1:]) != (True, True, 1, False)] == []
