"""Jurnal, baris jurnal, dan pemetaan peran akun (#425, ACC-02/ACC-03, ADR 0023 §4)

Trigger menjaga jurnal juga dari SQL langsung, yang tidak dilihat penjaga ORM (ADR 0021 §10). Semua
penolakannya ber-SQLSTATE 23514 dengan nama constraint:

- `accounting_journal_insert_draft`: jurnal disimpan langsung terposting;
- `accounting_journal_min_lines`, `accounting_journal_balanced`, `accounting_journal_group_account`:
  syarat memposting (baris terhapus tidak dihitung);
- `accounting_journal_posted_locked`: mengubah atau menghapus jurnal terposting maupun barisnya;
- `accounting_journal_line_move`: memindah baris ke jurnal lain;
- `accounting_journal_read_committed`: memposting di isolasi lain. Snapshot lama tidak memuat baris
  yang baru disimpan transaksi lain, jadi jumlahnya bisa salah.

Kunci: penulis baris mengunci jurnalnya (`FOR NO KEY UPDATE`) lalu membaca statusnya; UPDATE yang
memposting mengunci jurnal yang sama, lalu akun-akunnya (`FOR SHARE`, urut id). Fungsinya berjalan
dengan hak pemanggil, jadi RLS tetap berlaku.

Role aplikasi tidak mendapat DELETE dan TRUNCATE: draft cukup dihapus lunak. Downgrade menghapus
ketiga tabel beserta SEMUA jurnal yang sudah terposting; cadangkan dulu bila berisi data.

Revision ID: 0040
Revises: 0039
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("accounting_journals", "accounting_journal_lines", "accounting_account_roles")
ADMIN_PERMISSIONS: tuple[str, ...] = ()  # izin jurnal menyusul bersama endpoint-nya

GUARD_JOURNAL = """
CREATE FUNCTION accounting_guard_journal() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
  v_lines bigint;
  v_debit numeric;
  v_credit numeric;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status = 'posted' THEN
      RAISE EXCEPTION 'a journal is saved as draft before it is posted'
        USING ERRCODE = 'check_violation', TABLE = TG_TABLE_NAME,
              CONSTRAINT = 'accounting_journal_insert_draft';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'posted' THEN
    RAISE EXCEPTION 'posted journal % cannot be changed or deleted', OLD.id
      USING ERRCODE = 'check_violation', TABLE = TG_TABLE_NAME,
            CONSTRAINT = 'accounting_journal_posted_locked';
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  IF NEW.status <> 'posted' THEN
    RETURN NEW;
  END IF;

  -- Baris jurnal ini sudah terkunci oleh UPDATE-nya, jadi tidak ada penulis baris lain yang
  -- berjalan, dan query di bawah membaca semua yang sudah mereka simpan.
  IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
    RAISE EXCEPTION 'journals are posted in a read committed transaction'
      USING ERRCODE = 'check_violation', TABLE = TG_TABLE_NAME,
            CONSTRAINT = 'accounting_journal_read_committed';
  END IF;
  SELECT count(*), sum(l.debit), sum(l.credit) INTO v_lines, v_debit, v_credit
    FROM public.accounting_journal_lines l
   WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = NEW.id AND l.deleted_at IS NULL;
  IF v_lines < 2 THEN
    RAISE EXCEPTION 'journal % needs at least two lines', NEW.id
      USING ERRCODE = 'check_violation', TABLE = TG_TABLE_NAME,
            CONSTRAINT = 'accounting_journal_min_lines';
  END IF;
  IF v_debit IS DISTINCT FROM v_credit THEN
    RAISE EXCEPTION 'journal % is not balanced: debit %, credit %', NEW.id, v_debit, v_credit
      USING ERRCODE = 'check_violation', TABLE = TG_TABLE_NAME,
            CONSTRAINT = 'accounting_journal_balanced';
  END IF;
  -- Akun yang sedang diubah menjadi kelompok ditunggu, lalu dibaca ulang.
  PERFORM 1 FROM public.accounting_accounts a
    WHERE a.tenant_id = NEW.tenant_id AND a.id IN (
      SELECT l.account_id FROM public.accounting_journal_lines l
       WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = NEW.id AND l.deleted_at IS NULL)
    ORDER BY a.id FOR SHARE OF a;
  IF EXISTS (
    SELECT FROM public.accounting_journal_lines l
      JOIN public.accounting_accounts a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
     WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = NEW.id AND l.deleted_at IS NULL
       AND a.is_group) THEN
    RAISE EXCEPTION 'journal % uses a group account', NEW.id
      USING ERRCODE = 'check_violation', TABLE = TG_TABLE_NAME,
            CONSTRAINT = 'accounting_journal_group_account';
  END IF;
  RETURN NEW;
END
$fn$
"""

GUARD_LINE = """
CREATE FUNCTION accounting_guard_journal_line() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
  v_tenant_id uuid := CASE WHEN TG_OP = 'INSERT' THEN NEW.tenant_id ELSE OLD.tenant_id END;
  v_journal_id uuid := CASE WHEN TG_OP = 'INSERT' THEN NEW.journal_id ELSE OLD.journal_id END;
  v_status text;
BEGIN
  SELECT j.status INTO v_status FROM public.accounting_journals j
   WHERE j.tenant_id = v_tenant_id AND j.id = v_journal_id
     FOR NO KEY UPDATE;
  IF NOT FOUND THEN  -- tidak ada, atau milik tenant lain (RLS): sama dengan galat FK
    RAISE EXCEPTION 'journal % does not exist', v_journal_id
      USING ERRCODE = 'foreign_key_violation', TABLE = TG_TABLE_NAME,
            CONSTRAINT = 'fk_accounting_journal_lines_journal_id';
  END IF;
  IF v_status = 'posted' THEN
    RAISE EXCEPTION 'lines of posted journal % cannot be changed', v_journal_id
      USING ERRCODE = 'check_violation', TABLE = TG_TABLE_NAME,
            CONSTRAINT = 'accounting_journal_posted_locked';
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' AND (NEW.journal_id, NEW.tenant_id, NEW.company_id)
     IS DISTINCT FROM (OLD.journal_id, OLD.tenant_id, OLD.company_id) THEN
    RAISE EXCEPTION 'a line cannot move to another journal'
      USING ERRCODE = 'check_violation', TABLE = TG_TABLE_NAME,
            CONSTRAINT = 'accounting_journal_line_move';
  END IF;
  RETURN NEW;
END
$fn$
"""

TRIGGERS = (
    "CREATE TRIGGER accounting_journals_guard BEFORE INSERT OR UPDATE OR DELETE "
    "ON accounting_journals FOR EACH ROW EXECUTE FUNCTION accounting_guard_journal()",
    "CREATE TRIGGER accounting_journal_lines_guard BEFORE INSERT OR UPDATE OR DELETE "
    "ON accounting_journal_lines FOR EACH ROW EXECUTE FUNCTION accounting_guard_journal_line()",
)

GRANT_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    GRANT SELECT, INSERT, UPDATE ON accounting_journals, accounting_journal_lines,
      accounting_account_roles TO app_runtime;
    REVOKE DELETE, TRUNCATE ON accounting_journals, accounting_journal_lines,
      accounting_account_roles FROM app_runtime;
  END IF;
END $$
"""


def upgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table(
        "accounting_journals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(length=64), nullable=True),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column("memo", sa.Text(), nullable=True),
        sa.Column("source_type", sa.String(length=64), nullable=True),
        sa.Column("source_id", sa.Uuid(), nullable=True),
        sa.Column("source_event", sa.String(length=64), nullable=True),
        sa.Column("reversal_of_id", sa.Uuid(), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("posted_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.Uuid(), nullable=True),
        sa.Column("delete_batch_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "custom_fields",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status = 'posted' AND number IS NOT NULL AND posted_at IS NOT NULL AND deleted_at IS NULL) OR (status <> 'posted' AND number IS NULL AND posted_at IS NULL AND posted_by IS NULL)",
            name=op.f("ck_accounting_journals_posted_fields"),
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'posted')", name=op.f("ck_accounting_journals_status")
        ),
        sa.CheckConstraint(
            "num_nulls(source_type, source_id, source_event) IN (0, 3)",
            name=op.f("ck_accounting_journals_source_complete"),
        ),
        sa.CheckConstraint(
            "reversal_of_id <> id", name=op.f("ck_accounting_journals_not_own_reversal")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id", "reversal_of_id"],
            [
                "accounting_journals.tenant_id",
                "accounting_journals.company_id",
                "accounting_journals.id",
            ],
            name="fk_accounting_journals_reversal_of_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["companies.tenant_id", "companies.id"],
            name=op.f("fk_accounting_journals_tenant_id_companies"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounting_journals")),
        sa.UniqueConstraint(
            "tenant_id",
            "company_id",
            "id",
            name=op.f("uq_accounting_journals_tenant_id_company_id_id"),
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_accounting_journals_tenant_id_id"),
    )
    op.create_index(
        "ix_accounting_journals_entry_date",
        "accounting_journals",
        ["tenant_id", "company_id", "entry_date"],
        unique=False,
    )
    op.create_index(
        "ix_accounting_journals_reversal_of_id",
        "accounting_journals",
        ["tenant_id", "company_id", "reversal_of_id"],
        unique=False,
    )
    op.create_index(
        "uq_accounting_journals_number",
        "accounting_journals",
        ["tenant_id", "company_id", "number"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_accounting_journals_reversal_of",
        "accounting_journals",
        ["tenant_id", "reversal_of_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_accounting_journals_source",
        "accounting_journals",
        ["tenant_id", "company_id", "source_type", "source_id", "source_event"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "accounting_account_roles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.Uuid(), nullable=True),
        sa.Column("delete_batch_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "custom_fields",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role ~ '^[a-z][a-z0-9_]*$'", name=op.f("ck_accounting_account_roles_role")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id", "account_id"],
            [
                "accounting_accounts.tenant_id",
                "accounting_accounts.company_id",
                "accounting_accounts.id",
            ],
            name="fk_accounting_account_roles_account_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["companies.tenant_id", "companies.id"],
            name=op.f("fk_accounting_account_roles_tenant_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounting_account_roles")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_accounting_account_roles_tenant_id_id"),
    )
    op.create_index(
        "ix_accounting_account_roles_account_id",
        "accounting_account_roles",
        ["tenant_id", "company_id", "account_id"],
        unique=False,
    )
    op.create_index(
        "uq_accounting_account_roles_role",
        "accounting_account_roles",
        ["tenant_id", "company_id", "role"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "accounting_journal_lines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("journal_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column(
            "debit", sa.Numeric(precision=20, scale=4), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "credit", sa.Numeric(precision=20, scale=4), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.Uuid(), nullable=True),
        sa.Column("delete_batch_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "custom_fields",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "debit >= 0 AND credit >= 0 AND (debit > 0) <> (credit > 0) AND debit <> 'NaN'::numeric AND credit <> 'NaN'::numeric",
            name=op.f("ck_accounting_journal_lines_one_side"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id", "account_id"],
            [
                "accounting_accounts.tenant_id",
                "accounting_accounts.company_id",
                "accounting_accounts.id",
            ],
            name="fk_accounting_journal_lines_account_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id", "journal_id"],
            [
                "accounting_journals.tenant_id",
                "accounting_journals.company_id",
                "accounting_journals.id",
            ],
            name="fk_accounting_journal_lines_journal_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounting_journal_lines")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_accounting_journal_lines_tenant_id_id"),
    )
    op.create_index(
        "ix_accounting_journal_lines_account_id",
        "accounting_journal_lines",
        ["tenant_id", "company_id", "account_id", "journal_id"],
        unique=False,
    )
    op.create_index(
        "ix_accounting_journal_lines_journal_id",
        "accounting_journal_lines",
        ["tenant_id", "journal_id", "position"],
        unique=False,
    )
    # ### end Alembic commands ###
    for statement in (GUARD_JOURNAL, GUARD_LINE, *TRIGGERS):
        op.execute(statement)
    for table in TABLES:
        enable_tenant_rls(table)
    op.execute(GRANT_SQL)


def downgrade() -> None:
    """Menghapus semua jurnal. Trigger ikut hilang bersama tabelnya; DROP TABLE tidak memicunya."""
    for table in reversed(TABLES):
        disable_tenant_rls(table)
    op.drop_table("accounting_account_roles")
    op.drop_table("accounting_journal_lines")
    op.drop_table("accounting_journals")
    op.execute("DROP FUNCTION accounting_guard_journal_line()")
    op.execute("DROP FUNCTION accounting_guard_journal()")
