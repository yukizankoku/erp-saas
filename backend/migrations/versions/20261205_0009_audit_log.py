"""audit_log: jejak audit append-only, partisi bulanan, RLS per partisi (CORE-AUD-01/02/04, #9; ADR 0010)

Tabel `audit_log` dipartisi RANGE(occurred_at) per bulan (2026-12 s.d. 2028-12 + DEFAULT). RLS
ENABLE + FORCE + policy `tenant_isolation` di induk DAN setiap partisi (akses langsung ke nama
partisi tetap terisolasi), dan `app_runtime` TIDAK diberi hak apa pun pada partisi — akses hanya
lewat induk (hak partisi tidak dicek saat lewat induk). `app_runtime` pada induk: SELECT + INSERT
saja (tanpa UPDATE/DELETE/TRUNCATE). `infra/sql/app_runtime.sql` mencabut ulang hak itu setelah
`GRANT ... ON ALL TABLES` (idempoten).

Helper partisi masa depan (dijalankan role owner, bukan `app_runtime`):
`SELECT audit_log_create_partition('2029-01-01')` — lihat docs/runbooks/audit-partitions.md.

PERLU REBASE: PR terbuka menambah 0008; setelah merge ubah `down_revision` ke head terbaru.

Revision ID: 0009
Revises: 0006
Create Date: 2026-12-05 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import POLICY_NAME, TENANT_PREDICATE
from app.framework.audit.context import SOURCES
from app.framework.audit.models import ACTIONS

revision: str = "0009"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Hak `app_runtime` (dilewati bila role belum ada). Induk: SELECT + INSERT; partisi: tanpa hak.
# Dipakai juga test dengan mengganti nama role.
GRANTS_SQL = """
DO $$
DECLARE
  part regclass;
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON audit_log FROM app_runtime;
    GRANT SELECT, INSERT ON audit_log TO app_runtime;
    FOR part IN SELECT inhrelid::regclass FROM pg_inherits WHERE inhparent = 'audit_log'::regclass
    LOOP
      EXECUTE format('REVOKE ALL ON TABLE %s FROM app_runtime', part);
    END LOOP;
  END IF;
END
$$
"""

SECURE_PARTITION_FN = f"""
CREATE FUNCTION audit_log_secure_partition(p_name text) RETURNS void
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $fn$
BEGIN
  EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', p_name);
  EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', p_name);
  EXECUTE format('DROP POLICY IF EXISTS {POLICY_NAME} ON %I', p_name);
  EXECUTE format(
    'CREATE POLICY {POLICY_NAME} ON %I USING (%s) WITH CHECK (%s)',
    p_name, $p${TENANT_PREDICATE}$p$, $p${TENANT_PREDICATE}$p$
  );
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    EXECUTE format('REVOKE ALL ON TABLE %I FROM app_runtime', p_name);
  END IF;
END
$fn$
"""  # noqa: S608 - konstanta modul, bukan input

CREATE_PARTITION_FN = """
CREATE FUNCTION audit_log_create_partition(p_month date) RETURNS text
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $fn$
DECLARE
  v_start timestamptz := (date_trunc('month', p_month)::timestamp) AT TIME ZONE 'UTC';
  v_end timestamptz := (date_trunc('month', p_month)::timestamp + interval '1 month')
                       AT TIME ZONE 'UTC';
  v_name text := format('audit_log_y%sm%s', to_char(p_month, 'YYYY'), to_char(p_month, 'MM'));
BEGIN
  IF to_regclass(format('public.%I', v_name)) IS NULL THEN
    EXECUTE format(
      'CREATE TABLE %I PARTITION OF audit_log FOR VALUES FROM (%L) TO (%L)',
      v_name, v_start, v_end
    );
  END IF;
  PERFORM audit_log_secure_partition(v_name);
  RETURN v_name;
END
$fn$
"""

LOCK_DOWN_FUNCTIONS = (
    "REVOKE ALL ON FUNCTION audit_log_secure_partition(text) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION audit_log_create_partition(date) FROM PUBLIC",
)


def upgrade() -> None:
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=True),
        sa.Column("entity_id", sa.Uuid(), nullable=True),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("changes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("ip", sa.String(length=45), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "action IN (" + ", ".join(repr(a) for a in ACTIONS) + ")",
            name=op.f("ck_audit_log_action"),
        ),
        sa.CheckConstraint(
            "source IN (" + ", ".join(repr(s) for s in SOURCES) + ")",
            name=op.f("ck_audit_log_source"),
        ),
        sa.PrimaryKeyConstraint("id", "occurred_at", name=op.f("pk_audit_log")),
        postgresql_partition_by="RANGE (occurred_at)",
    )
    # Indeks pada induk otomatis dibuat di setiap partisi (termasuk yang dibuat kemudian).
    op.create_index("ix_audit_log_tenant_id_occurred_at", "audit_log", ["tenant_id", "occurred_at"])
    op.create_index(
        "ix_audit_log_tenant_id_entity",
        "audit_log",
        ["tenant_id", "entity_type", "entity_id", "occurred_at"],
    )
    op.create_index(
        "ix_audit_log_tenant_id_actor", "audit_log", ["tenant_id", "actor_user_id", "occurred_at"]
    )
    # RLS induk (policy induk berlaku untuk akses lewat induk).
    op.execute("ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_log FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {POLICY_NAME} ON audit_log "
        f"USING ({TENANT_PREDICATE}) WITH CHECK ({TENANT_PREDICATE})"
    )
    op.execute(SECURE_PARTITION_FN)
    op.execute(CREATE_PARTITION_FN)
    for statement in LOCK_DOWN_FUNCTIONS:
        op.execute(statement)
    op.execute(
        "SELECT audit_log_create_partition(m::date) "
        "FROM generate_series('2026-12-01'::date, '2028-12-01'::date, interval '1 month') AS m"
    )
    op.execute("CREATE TABLE audit_log_default PARTITION OF audit_log DEFAULT")
    op.execute("SELECT audit_log_secure_partition('audit_log_default')")
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    op.drop_table("audit_log")  # ikut menghapus semua partisi, policy, dan indeks
    op.execute("DROP FUNCTION IF EXISTS audit_log_create_partition(date)")
    op.execute("DROP FUNCTION IF EXISTS audit_log_secure_partition(text)")
