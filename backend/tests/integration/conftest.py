"""Fixture test integrasi pada PostgreSQL nyata dengan RLS aktif (ADR 0004 §8).

- URL hanya dari env `DATABASE_URL` (sengaja bukan `Settings`, yang juga membaca `.env.local`
  berisi database Neon). Tanpa `DATABASE_URL`: skip di lokal, **gagal** bila `CI=true`.
- `admin_engine`: role dari URL, wajib superuser (DDL, role, seed). Database non-superuser
  (mis. Neon) ditolak agar test tidak pernah membuat role/tabel di database bersama.
- `app_engine`: koneksi yang `SET ROLE app_rls_test` (NOLOGIN NOSUPERUSER NOBYPASSRLS) saat
  connect sehingga semua query aplikasi di test berjalan di bawah RLS; guard memastikan role aktif
  benar-benar tidak bisa melewati RLS (mencegah hijau palsu).
- Tabel uji dibuat ulang per sesi pytest lewat helper RLS produksi dan dihapus di akhir.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.db import engine_options, to_async_url
from app.core.tenancy.rls import tenant_rls_sql
from tests.integration.models import (
    ApprovalDoc,
    ApprovalDocB,
    AuditProbe,
    Bill,
    BillLine,
    BillTax,
    IntegrationBase,
    Item,
    ItemChild,
    LegalDoc,
    LockedNote,
    Order,
    OrderLine,
    Part,
    RecycleDoc,
    RecycleLine,
)

APP_TEST_ROLE = "app_rls_test"

ROLE_SQL = [
    f"""
    DO $$
    BEGIN
      IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_TEST_ROLE}') THEN
        CREATE ROLE {APP_TEST_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
      END IF;
    END
    $$
    """,
    # Paksa atribut aman walau role sudah ada dari run sebelumnya.
    f"ALTER ROLE {APP_TEST_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE",
    f"GRANT USAGE ON SCHEMA public TO {APP_TEST_ROLE}",
]


BACKEND_DIR = Path(__file__).resolve().parents[2]


def audit_grants_sql(role: str) -> str:
    """Hak `app_runtime` pada `audit_log` persis seperti migrasi 0009, untuk `role` uji."""
    path = next((BACKEND_DIR / "migrations" / "versions").glob("*_0009_audit_log.py"))
    spec = spec_from_file_location(f"migration_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.GRANTS_SQL).replace("app_runtime", role)


def notification_grants_sql(role: str) -> str:
    """Hak `app_runtime` pada tabel notifikasi persis seperti migrasi 0015, untuk `role` uji."""
    path = next((BACKEND_DIR / "migrations" / "versions").glob("*_0015_notifications.py"))
    spec = spec_from_file_location(f"migration_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.GRANTS_SQL).replace("app_runtime", role)


def approval_grants_sql(role: str) -> str:
    """Hak `app_runtime` pada tabel approval persis seperti migrasi 0017, untuk `role` uji."""
    path = next((BACKEND_DIR / "migrations" / "versions").glob("*_0017_approval.py"))
    spec = spec_from_file_location(f"migration_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.GRANTS_SQL).replace("app_runtime", role)


UNLIMITED_PLAN_SQL = text(
    "INSERT INTO tenant_plans (tenant_id, plan_code, status) VALUES (:t, 'enterprise', 'active') "
    "ON CONFLICT (tenant_id) DO UPDATE SET plan_code = 'enterprise', status = 'active', "
    "trial_ends_at = NULL, overrides = '{}'::jsonb"
)


async def unlimited_plan(session: AsyncSession, tenant_id: UUID) -> None:
    """Paket tanpa batas untuk fixture (sesi owner): kuota paket ADR 0020 diuji di test khusus,
    tidak membatasi test lain yang membuat banyak company/member."""
    await session.execute(UNLIMITED_PLAN_SQL, {"t": tenant_id})
    session.info.pop("plans.current", None)  # cache paket transaksi ini


def tenant_plans_grants_sql(role: str) -> str:
    """Hak `app_runtime` pada `tenant_plans` + EXECUTE `platform_start_trial` (migrasi 0018)."""
    path = next((BACKEND_DIR / "migrations" / "versions").glob("*_0018_tenant_plans.py"))
    spec = spec_from_file_location(f"migration_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.GRANTS_SQL).replace("app_runtime", role)


RUNTIME_GRANTS_SQL = """
    DO $$
    DECLARE r record;
    BEGIN
      FOR r IN
        SELECT c.oid::regclass AS rel, c.relkind, a.privilege_type
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN LATERAL aclexplode(c.relacl) a
        WHERE n.nspname = 'public' AND a.grantee = 'app_runtime'::regrole
      LOOP
        EXECUTE format('GRANT %s ON %s %s TO __ROLE__', r.privilege_type,
                       CASE WHEN r.relkind = 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, r.rel);
      END LOOP;
      FOR r IN
        SELECT c.oid::regclass AS rel, att.attname, a.privilege_type
        FROM pg_attribute att
        JOIN pg_class c ON c.oid = att.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN LATERAL aclexplode(att.attacl) a
        WHERE n.nspname = 'public' AND a.grantee = 'app_runtime'::regrole
      LOOP
        EXECUTE format('GRANT %s (%I) ON TABLE %s TO __ROLE__', r.privilege_type, r.attname, r.rel);
      END LOOP;
      FOR r IN
        SELECT p.oid::regprocedure AS fn
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        CROSS JOIN LATERAL aclexplode(p.proacl) a
        WHERE n.nspname = 'public' AND a.grantee = 'app_runtime'::regrole
          AND a.privilege_type = 'EXECUTE'
      LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO __ROLE__', r.fn);
      END LOOP;
    END
    $$
    """


def runtime_grants_sql(role: str) -> str:
    """Salin hak `app_runtime` hasil migrasi (tabel, kolom, fungsi di skema public) ke `role` uji.

    Sumbernya katalog setelah `upgrade head`, jadi grant uji selalu sama dengan produksi dan setiap
    file test bisa jalan sendiri di database baru (#224), tanpa bergantung urutan file lain.
    """
    assert role.isidentifier(), role  # nama role konstanta test, bukan input
    return RUNTIME_GRANTS_SQL.replace("__ROLE__", role)


def _upgrade_head(connection: Connection) -> None:
    config = Config()  # tanpa file ini env.py tidak memanggil fileConfig (logging pytest utuh)
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if url:
        return to_async_url(url)
    if os.environ.get("CI", "").lower() == "true":
        pytest.fail(
            "DATABASE_URL wajib di CI: test integrasi RLS tidak boleh di-skip", pytrace=False
        )
    pytest.skip("butuh DATABASE_URL (CI / scripts/dev_pg.sh)")


# Migrasi memberi grant ke `app_runtime` hanya bila role itu ada (produksi: infra/sql/).
# Container CI kosong tidak memilikinya, jadi dibuat (tanpa hak istimewa) sebelum migrasi pertama
# agar `runtime_grants_sql` punya sumber yang sama dengan produksi (#224).
RUNTIME_ROLE_SQL = """
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    CREATE ROLE app_runtime NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
EXCEPTION WHEN duplicate_object THEN NULL;  -- sesi test paralel di cluster yang sama
END
$$
"""


async def _ensure_runtime_role(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(RUNTIME_ROLE_SQL))
    finally:
        await engine.dispose()


async def _is_superuser(url: str) -> bool:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return bool(
                await conn.scalar(
                    text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
                )
            )
    finally:
        await engine.dispose()


async def _setup(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            for statement in ROLE_SQL:
                await conn.execute(text(statement))
            await conn.run_sync(IntegrationBase.metadata.drop_all)
            await conn.run_sync(IntegrationBase.metadata.create_all)
            # Tulis BaseRecord otomatis menulis `audit_log` (ADR 0010): skema migrasi wajib ada,
            # dan role uji (setara app_runtime) boleh INSERT + SELECT di sana.
            await conn.run_sync(_upgrade_head)
            await conn.execute(text(runtime_grants_sql(APP_TEST_ROLE)))
            await conn.execute(text(audit_grants_sql(APP_TEST_ROLE)))
            await conn.execute(text(notification_grants_sql(APP_TEST_ROLE)))
            await conn.execute(text(approval_grants_sql(APP_TEST_ROLE)))
            await conn.execute(text(tenant_plans_grants_sql(APP_TEST_ROLE)))
            for model in (
                ApprovalDoc,
                ApprovalDocB,
                Item,
                ItemChild,
                AuditProbe,
                RecycleDoc,
                RecycleLine,
                LegalDoc,
                LockedNote,
                Bill,
                BillLine,
                BillTax,
                Part,
                Order,
                OrderLine,
            ):
                for statement in tenant_rls_sql(model.__tablename__):
                    await conn.execute(text(statement))
                # LockedNote meniru tabel seperti `attachments`: tanpa DELETE bagi role aplikasi.
                privileges = (
                    "SELECT, INSERT, UPDATE"
                    if model is LockedNote
                    else "SELECT, INSERT, UPDATE, DELETE"
                )
                await conn.execute(
                    text(f"GRANT {privileges} ON {model.__tablename__} TO {APP_TEST_ROLE}")
                )
    finally:
        await engine.dispose()


async def _teardown(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(IntegrationBase.metadata.drop_all)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def database_url() -> str:
    url = _database_url()
    # Semua fixture (termasuk meta-test yang menjalankan migrasi) melewati guard ini.
    if not asyncio.run(_is_superuser(url)):
        pytest.fail(
            "DATABASE_URL harus menunjuk ke database uji lokal/CI dengan role superuser",
            pytrace=False,
        )
    asyncio.run(_ensure_runtime_role(url))  # sebelum migrasi mana pun di sesi ini
    return url


@pytest.fixture(scope="session")
def rls_tables(database_url: str) -> Iterator[None]:
    asyncio.run(_setup(database_url))
    yield
    asyncio.run(_teardown(database_url))


@pytest.fixture
async def admin_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url, poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def app_engine(database_url: str, rls_tables: None) -> AsyncIterator[AsyncEngine]:
    # Opsi engine produksi (NullPool, tanpa cache prepared statement) + SET ROLE ke role uji.
    engine = create_async_engine(database_url, **engine_options(0))

    @event.listens_for(engine.sync_engine, "connect")
    def _set_role(dbapi_connection: Any, connection_record: Any) -> None:
        # Di luar transaksi adapter → bertahan selama koneksi hidup (NullPool: satu checkout).
        dbapi_connection.run_async(lambda conn: conn.execute(f"SET ROLE {APP_TEST_ROLE}"))

    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles "
                    "WHERE rolname = current_user"
                )
            )
        ).one()
    if tuple(row) != (APP_TEST_ROLE, False, False):
        pytest.fail(f"role aplikasi test dapat melewati RLS: {tuple(row)}", pytrace=False)
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(app_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(app_engine, expire_on_commit=False)
