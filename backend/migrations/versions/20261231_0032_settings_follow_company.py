"""Pengaturan ikut hilang saat perusahaannya dihapus permanen (#323, CORE-REC-05; ADR 0013 §5)

- FK tabel pengaturan ke `companies`/`branches`/`warehouses` (dan turunannya) menjadi
  `ON DELETE CASCADE`. Role runtime tetap tanpa DELETE pada tabel itu: barisnya hanya bisa hilang
  bersama induk yang di-purge dari Recycle Bin.
- Dokumen dan pengajuan persetujuan tetap `RESTRICT`, jadi masih menahan. Tidak ada data yang
  berubah.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-31 03:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COMPANY = ("companies", ("company_id",))
# tabel, nama constraint, (tabel induk, kolom selain tenant_id)
FOREIGN_KEYS: tuple[tuple[str, str, tuple[str, tuple[str, ...]]], ...] = (
    *(
        (table, f"fk_{table}_tenant_id_companies", COMPANY)
        for table in (
            "number_series",
            "tenant_modules",
            "exchange_rates",
            "approval_flows",
            "custom_field_definitions",
            "iam_membership_scopes",
        )
    ),
    *(
        (table, f"fk_{table}_branch_same_company", ("branches", ("company_id", "branch_id")))
        for table in ("number_series", "iam_membership_scopes")
    ),
    (
        "iam_membership_scopes",
        "fk_iam_membership_scopes_warehouse_same_company",
        ("warehouses", ("company_id", "warehouse_id")),
    ),
    (
        "number_series_counters",
        "fk_number_series_counters_tenant_id_number_series",
        ("number_series", ("series_id",)),
    ),
    (
        "approval_flow_versions",
        "fk_approval_flow_versions_tenant_id_approval_flows",
        ("approval_flows", ("flow_id",)),
    ),
    (
        "approval_flow_routes",
        "fk_approval_flow_routes_tenant_id_approval_flow_versions",
        ("approval_flow_versions", ("version_id",)),
    ),
    (
        "approval_flow_levels",
        "fk_approval_flow_levels_tenant_id_approval_flow_routes",
        ("approval_flow_routes", ("route_id",)),
    ),
)


def _set_ondelete(action: str) -> None:
    for table, name, (parent, columns) in FOREIGN_KEYS:
        referred = (*columns[:-1], "id")  # kolom terakhir merujuk `id` induk
        op.drop_constraint(op.f(name), table, type_="foreignkey")
        op.create_foreign_key(
            op.f(name),
            table,
            parent,
            ["tenant_id", *columns],
            ["tenant_id", *referred],
            ondelete=action,
        )


def upgrade() -> None:
    _set_ondelete("CASCADE")


def downgrade() -> None:
    _set_ondelete("RESTRICT")
