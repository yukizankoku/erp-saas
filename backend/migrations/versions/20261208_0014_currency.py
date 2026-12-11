"""currency: mata uang (global) & kurs per tanggal; FK companies.functional_currency (#18; ADR 0016)

- currencies: tabel GLOBAL (tanpa tenant_id/RLS), `app_runtime` hanya SELECT; di-seed ISO 4217
  (subset `app.core.money`). Tulis lewat role owner/platform.
- exchange_rates: tabel tenant (BaseRecord) dengan RLS FORCE; SELECT, INSERT, UPDATE untuk
  `app_runtime` (tanpa DELETE/TRUNCATE; soft delete). `infra/sql/app_runtime.sql` mencabut ulang.
- companies.functional_currency (sudah ada, NOT NULL) mendapat FK ke currencies (non-destruktif;
  gagal bila ada company dengan kode di luar seed — periksa data lebih dulu).

Revision ID: 0014
Revises: 0011
Create Date: 2026-12-08 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0014"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (kode, nama, unit minor) — salinan beku; sumber presisi aplikasi: app.core.money.
SEED: tuple[tuple[str, str, int], ...] = (
    ("IDR", "Indonesian Rupiah", 0),
    ("USD", "US Dollar", 2),
    ("EUR", "Euro", 2),
    ("SGD", "Singapore Dollar", 2),
    ("JPY", "Japanese Yen", 0),
    ("CNY", "Chinese Yuan", 2),
    ("MYR", "Malaysian Ringgit", 2),
    ("AUD", "Australian Dollar", 2),
    ("GBP", "Pound Sterling", 2),
    ("SAR", "Saudi Riyal", 2),
    ("HKD", "Hong Kong Dollar", 2),
    ("THB", "Thai Baht", 2),
    ("KRW", "South Korean Won", 0),
    ("INR", "Indian Rupee", 2),
    ("VND", "Vietnamese Dong", 0),
    ("PHP", "Philippine Peso", 2),
    ("AED", "UAE Dirham", 2),
    ("CHF", "Swiss Franc", 2),
    ("NZD", "New Zealand Dollar", 2),
    ("CAD", "Canadian Dollar", 2),
    ("BHD", "Bahraini Dinar", 3),
    ("KWD", "Kuwaiti Dinar", 3),
)

GRANTS_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    REVOKE ALL ON currencies FROM app_runtime;
    GRANT SELECT ON currencies TO app_runtime;
    REVOKE ALL ON exchange_rates FROM app_runtime;
    GRANT SELECT, INSERT, UPDATE ON exchange_rates TO app_runtime;
  END IF;
END
$$
"""


def upgrade() -> None:
    currencies = op.create_table(
        "currencies",
        sa.Column("code", sa.String(length=3), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("minor_unit", sa.SmallInteger(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("code ~ '^[A-Z]{3}$'", name=op.f("ck_currencies_code")),
        sa.CheckConstraint("minor_unit BETWEEN 0 AND 4", name=op.f("ck_currencies_minor_unit")),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_currencies")),
    )
    op.bulk_insert(currencies, [{"code": c, "name": n, "minor_unit": m} for c, n, m in SEED])
    op.create_table(
        "exchange_rates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("from_currency", sa.String(length=3), nullable=False),
        sa.Column("to_currency", sa.String(length=3), nullable=False),
        sa.Column("rate_date", sa.Date(), nullable=False),
        sa.Column(
            "rate_type",
            sa.String(length=12),
            server_default=sa.text("'transaction'"),
            nullable=False,
        ),
        sa.Column("rate", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column(
            "source", sa.String(length=8), server_default=sa.text("'manual'"), nullable=False
        ),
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
            "rate_type IN ('transaction', 'tax')", name=op.f("ck_exchange_rates_rate_type")
        ),
        sa.CheckConstraint("source IN ('manual', 'import')", name=op.f("ck_exchange_rates_source")),
        sa.CheckConstraint("rate > 0", name=op.f("ck_exchange_rates_rate_positive")),
        sa.CheckConstraint(
            "from_currency <> to_currency", name=op.f("ck_exchange_rates_distinct_pair")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["companies.tenant_id", "companies.id"],
            name=op.f("fk_exchange_rates_tenant_id_companies"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["from_currency"],
            ["currencies.code"],
            name=op.f("fk_exchange_rates_from_currency_currencies"),
        ),
        sa.ForeignKeyConstraint(
            ["to_currency"],
            ["currencies.code"],
            name=op.f("fk_exchange_rates_to_currency_currencies"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exchange_rates")),
        sa.UniqueConstraint("tenant_id", "id", name="uq_exchange_rates_tenant_id_id"),
    )
    op.create_index(
        "uq_exchange_rates_scope",
        "exchange_rates",
        ["tenant_id", "company_id", "from_currency", "to_currency", "rate_type", "rate_date"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.create_index(
        "ix_exchange_rates_lookup",
        "exchange_rates",
        ["tenant_id", "from_currency", "to_currency", "rate_type", "rate_date"],
    )
    enable_tenant_rls("exchange_rates")
    if not op.get_context().as_sql:  # mode offline (--sql) tak bisa membaca data
        bad = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT DISTINCT functional_currency FROM companies "
                    "WHERE functional_currency NOT IN (SELECT code FROM currencies)"
                )
            )
            .scalars()
            .all()
        )
        if bad:
            raise RuntimeError(
                "companies.functional_currency has codes missing from currencies: "
                f"{sorted(bad)}; add them to currencies (or fix the data) before migrating"
            )
    op.create_foreign_key(
        op.f("fk_companies_functional_currency_currencies"),
        "companies",
        "currencies",
        ["functional_currency"],
        ["code"],
        ondelete="RESTRICT",
    )
    op.execute(GRANTS_SQL)


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_companies_functional_currency_currencies"), "companies", type_="foreignkey"
    )
    disable_tenant_rls("exchange_rates")
    op.drop_index("ix_exchange_rates_lookup", table_name="exchange_rates")
    op.drop_index(
        "uq_exchange_rates_scope",
        table_name="exchange_rates",
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.drop_table("exchange_rates")
    op.drop_table("currencies")
