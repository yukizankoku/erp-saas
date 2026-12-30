"""Model IAM (CORE-IAM-01/03/05, ADR 0008 §2): keanggotaan, role, assignment role & scope.

Semua tabel = `BaseRecord` + RLS (migrasi 0006); FK antar-tabel bisnis komposit lewat `tenant_fk`.
`iam_memberships.user_id` merujuk tabel global `users` (FK satu kolom). Tanpa `__scope_columns__`:
scope membatasi data bisnis, bukan data IAM itu sendiri.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.plan_quota import QuotaGuard
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column

NOT_DELETED = text("deleted_at IS NULL")
# Status yang bisa dipilih admin. `invited` hanya lewat undangan, dan keluar dari status itu hanya
# lewat penerimaan atau pencabutan undangan (`invitations.py`).
MEMBERSHIP_STATUSES = ("active", "inactive")
INVITED = "invited"
# Status yang memakai kursi `max_users` (ADR 0020 §5); `inactive` tidak.
SEAT_STATUSES = ("active", INVITED)
MAX_ROLE_PERMISSIONS = 2000


def _holds_seat(values: Mapping[str, Any]) -> bool:
    # `status` kosong (None) = default server 'active' pada baris baru → dihitung (fail closed).
    return values["deleted_at"] is None and values["status"] in (None, *SEAT_STATUSES)


class Membership(BaseRecord, Base):
    __tablename__ = "iam_memberships"
    # Lapis kedua kursi `max_users` (#217): jalur resmi = `services._ensure_seat`.
    __plan_quota_guard__ = QuotaGuard("max_users", ("deleted_at", "status"), _holds_seat)
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="RESTRICT"),
        CheckConstraint("status IN ('active', 'inactive', 'invited')", name="status"),
        # Undangan belum punya user; member yang bisa masuk selalu punya.
        CheckConstraint("(status = 'invited') = (user_id IS NULL)", name="invited_without_user"),
        Index(
            "uq_iam_memberships_tenant_id_user_id",
            "tenant_id",
            "user_id",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index("ix_iam_memberships_user_id", "user_id"),
    )

    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'active'"))
    # True = melihat semua data tenant (tanpa baris scope); False tanpa baris scope = tidak ada.
    scope_all: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class Role(BaseRecord, Base):
    __tablename__ = "iam_roles"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="RESTRICT"),
        CheckConstraint(
            "NOT grants_all OR (template_key IS NOT NULL AND template_key = 'owner')",
            name="grants_all_owner_only",
        ),
        CheckConstraint(
            f"cardinality(permissions) <= {MAX_ROLE_PERMISSIONS}", name="permissions_max"
        ),
        Index(
            "uq_iam_roles_tenant_id_lower_name",
            "tenant_id",
            text("lower(name)"),
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "uq_iam_roles_tenant_id_template_key",
            "tenant_id",
            "template_key",
            unique=True,
            postgresql_where=text("template_key IS NOT NULL AND deleted_at IS NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, server_default=text("''"))
    template_key: Mapped[str | None] = mapped_column(String(32))
    # Hanya Owner: semua permission terdaftar, termasuk modul yang ditambahkan kelak.
    grants_all: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Array kode permission (bukan tabel join); ubah dengan meng-assign list baru.
    permissions: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))


class MembershipRole(BaseRecord, Base):
    __tablename__ = "iam_membership_roles"
    __table_args__ = (
        tenant_fk("iam_memberships", "membership_id", ondelete="CASCADE"),
        tenant_fk("iam_roles", "role_id", ondelete="RESTRICT"),
        Index(
            "uq_iam_membership_roles_tenant_id_membership_id_role_id",
            "tenant_id",
            "membership_id",
            "role_id",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index("ix_iam_membership_roles_tenant_id_role_id", "tenant_id", "role_id"),
    )

    membership_id: Mapped[UUID] = tenant_fk_column()
    role_id: Mapped[UUID] = tenant_fk_column()


class MembershipScope(BaseRecord, Base):
    """Satu baris = akses ke company (seluruhnya), atau ke satu cabang, atau ke satu gudang."""

    __tablename__ = "iam_membership_scopes"
    __table_args__ = (
        tenant_fk("iam_memberships", "membership_id", ondelete="CASCADE"),
        # Pengaturan: ikut hilang saat induknya dihapus permanen (ADR 0013 §5, #323).
        tenant_fk("companies", "company_id", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "branch_id"],
            ["branches.tenant_id", "branches.company_id", "branches.id"],
            name="fk_iam_membership_scopes_branch_same_company",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "warehouse_id"],
            ["warehouses.tenant_id", "warehouses.company_id", "warehouses.id"],
            name="fk_iam_membership_scopes_warehouse_same_company",
            ondelete="CASCADE",
        ),
        CheckConstraint("branch_id IS NULL OR warehouse_id IS NULL", name="branch_or_warehouse"),
        Index(
            "uq_iam_membership_scopes_tenant_id_membership_id_target",
            "tenant_id",
            "membership_id",
            "company_id",
            "branch_id",
            "warehouse_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=NOT_DELETED,
        ),
        Index("ix_iam_membership_scopes_tenant_id_company_id", "tenant_id", "company_id"),
    )

    membership_id: Mapped[UUID] = tenant_fk_column()
    company_id: Mapped[UUID] = tenant_fk_column()
    branch_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    warehouse_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)


class Invitation(BaseRecord, Base):
    """Undangan anggota (#65): role & scope-nya ada di membership `invited` yang dirujuk.

    Dua token terpisah, masing-masing sekali pakai dan berumur 3 hari: yang dikirim lewat email dan
    yang disalin admin. Hanya hash SHA-256 yang disimpan; dikosongkan saat diterima atau dicabut.
    `*_issued_by` = pembuat token: token hanya berlaku selama ia masih boleh memberi akses itu."""

    __tablename__ = "iam_invitations"
    __table_args__ = (
        tenant_fk("iam_memberships", "membership_id", ondelete="CASCADE"),
        CheckConstraint(
            "accepted_via IS NULL OR accepted_via IN ('email', 'link')", name="accepted_via"
        ),
        CheckConstraint("(accepted_at IS NULL) = (accepted_via IS NULL)", name="accepted_together"),
        Index(
            "uq_iam_invitations_tenant_id_email",
            "tenant_id",
            "email",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND accepted_at IS NULL"),
        ),
        Index(
            "uq_iam_invitations_tenant_id_membership_id",
            "tenant_id",
            "membership_id",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
    )

    __audit_redact__: ClassVar[frozenset[str]] = frozenset({"email"})

    membership_id: Mapped[UUID] = tenant_fk_column()
    # Dinormalisasi seperti `users.email`.
    email: Mapped[str] = mapped_column(String(254))
    email_token_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    email_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_issued_by: Mapped[UUID | None]
    link_token_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    link_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    link_issued_by: Mapped[UUID | None]
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_via: Mapped[str | None] = mapped_column(String(8))
