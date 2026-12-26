"""Model organisasi (CORE-ORG). `Tenant` = tabel GLOBAL (tanpa BaseRecord/RLS)."""

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uuid7
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column
from app.framework.ui_meta import Endpoints, FieldUI, ModelUI
from app.modules.currency import models as _currency_models  # noqa: F401  (FK companies -> currencies)
from app.modules.org import schemas

NOT_DELETED = text("deleted_at IS NULL")


def custom_fields_gin(table: str) -> Index:
    """Satu GIN `jsonb_path_ops` per tabel customizable (ADR 0014 §6): filter `@>` field kustom."""
    return Index(
        f"ix_{table}_custom_fields",
        "custom_fields",
        postgresql_using="gin",
        postgresql_ops={"custom_fields": "jsonb_path_ops"},
    )


class Tenant(Base):
    """Tabel global. Role runtime hanya SELECT (lihat migrasi); tulis lewat role owner/platform."""

    __tablename__ = "tenants"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    status: Mapped[str] = mapped_column(String(20), server_default=text("'active'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Company(BaseRecord, Base):
    __tablename__ = "companies"
    __custom_fields_model__: ClassVar[str] = "org.company"
    __plan_quota__ = "max_companies"
    __recyclable__ = True
    __recycle_search__ = ("code", "legal_name")
    # Purge (#125): lampiran induk `org.company` + objek logo dibersihkan GC lampiran.
    __attachment_parent__ = "org.company"
    __purge_storage_keys__ = ("logo_key",)
    # Prefiks kunci per kolom (setelah `t/<tenant>/`); `{id}` = id company.
    __storage_key_prefixes__: ClassVar[dict[str, str]] = {"logo_key": "logos/{id}/"}
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "org.company.view",
        "delete": "org.company.delete",
    }
    # Scope data (ADR 0008 §6); daftar company tetap tampil walau X-Company-Id aktif.
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "id"}
    __active_company_filter__: ClassVar[bool] = False
    # Audit (ADR 0010 §6): kunci storage & NPWP tak ditulis nilainya ke audit_log.
    __audit_redact__: ClassVar[frozenset[str]] = frozenset({"logo_key", "npwp"})
    # UI generik (ADR 0019).
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="org.company",
        read_schema=schemas.CompanyRead,
        create_schema=schemas.CompanyCreate,
        update_schema=schemas.CompanyUpdate,
        endpoints=Endpoints(base="/org/companies"),
        title_field="legal_name",
        list_columns=("code", "legal_name", "functional_currency", "default_language"),
        searchable=("code", "legal_name"),
        sortable=("code", "legal_name", "created_at"),
        filterable=("default_language", "functional_currency"),
        groupable=("functional_currency",),
        fields={"logo_key": FieldUI(hidden=True), "address": FieldUI(widget="textarea")},
        small=True,
        small_reason="Few legal entities per tenant; sorting without a dedicated index is cheap.",
    )
    __table_args__ = (
        custom_fields_gin("companies"),
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["functional_currency"], ["currencies.code"], ondelete="RESTRICT"),
        Index(
            "uq_companies_tenant_id_code",
            "tenant_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        CheckConstraint("fiscal_year_start_month BETWEEN 1 AND 12", name="fiscal_month"),
        CheckConstraint("default_language IN ('id', 'en')", name="language"),
        CheckConstraint("functional_currency ~ '^[A-Z]{3}$'", name="currency"),
    )

    code: Mapped[str] = mapped_column(String(32))
    legal_name: Mapped[str] = mapped_column(String(200))
    npwp: Mapped[str | None] = mapped_column(String(16))  # digit saja (15/16)
    address: Mapped[str] = mapped_column(Text, server_default=text("''"))
    logo_key: Mapped[str | None] = mapped_column(String(512))  # key port ObjectStorage
    functional_currency: Mapped[str] = mapped_column(String(3))
    timezone: Mapped[str] = mapped_column(String(64))
    default_language: Mapped[str] = mapped_column(String(2))
    fiscal_year_start_month: Mapped[int] = mapped_column(SmallInteger)
    # CORE-ORG-05; ubah dengan meng-assign dict baru (bukan mutasi in-place).
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


class Branch(BaseRecord, Base):
    __tablename__ = "branches"
    __custom_fields_model__: ClassVar[str] = "org.branch"
    __plan_quota__ = "max_branches"
    __recyclable__ = True
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "org.branch.view",
        "delete": "org.branch.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id", "branch": "id"}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="org.branch",
        read_schema=schemas.BranchRead,
        create_schema=schemas.BranchCreate,
        update_schema=schemas.BranchUpdate,
        endpoints=Endpoints(base="/org/branches"),
        title_field="name",
        list_columns=("code", "name", "company_id"),
        searchable=("code", "name"),
        sortable=("code",),  # uq (tenant_id, company_id, code)
        filterable=("company_id",),  # idem
        fields={"company_id": FieldUI(ref="org.company"), "address": FieldUI(widget="textarea")},
    )
    __table_args__ = (
        custom_fields_gin("branches"),
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        # Target FK komposit warehouses → branches (menjamin gudang & cabang satu company).
        UniqueConstraint("tenant_id", "company_id", "id"),
        Index(
            "uq_branches_tenant_id_company_id_code",
            "tenant_id",
            "company_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    address: Mapped[str] = mapped_column(Text, server_default=text("''"))
    timezone: Mapped[str | None] = mapped_column(String(64))  # NULL → ikut company


class Warehouse(BaseRecord, Base):
    __tablename__ = "warehouses"
    __custom_fields_model__: ClassVar[str] = "org.warehouse"
    __plan_quota__ = "max_warehouses"
    __recyclable__ = True
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "org.warehouse.view",
        "delete": "org.warehouse.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {
        "company": "company_id",
        "branch": "branch_id",
        "warehouse": "id",
    }
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="org.warehouse",
        read_schema=schemas.WarehouseRead,
        create_schema=schemas.WarehouseCreate,
        update_schema=schemas.WarehouseUpdate,
        endpoints=Endpoints(base="/org/warehouses"),
        title_field="name",
        list_columns=("code", "name", "company_id", "branch_id"),
        searchable=("code", "name"),
        sortable=("code",),  # uq (tenant_id, company_id, code)
        filterable=("company_id", "branch_id"),  # ix (tenant_id, company_id, branch_id)
        fields={
            "company_id": FieldUI(ref="org.company"),
            "branch_id": FieldUI(ref="org.branch"),
        },
    )
    __table_args__ = (
        custom_fields_gin("warehouses"),
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        # FK 3 kolom: branch wajib satu company; branch_id NULL melewati FK (MATCH SIMPLE).
        # Target FK komposit iam_membership_scopes → warehouses (gudang & company konsisten).
        UniqueConstraint("tenant_id", "company_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "branch_id"],
            ["branches.tenant_id", "branches.company_id", "branches.id"],
            name="fk_warehouses_branch_same_company",
            ondelete="RESTRICT",
        ),
        Index(
            "uq_warehouses_tenant_id_company_id_code",
            "tenant_id",
            "company_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "ix_warehouses_tenant_id_company_id_branch_id", "tenant_id", "company_id", "branch_id"
        ),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    branch_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
