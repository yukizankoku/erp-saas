"""Aktivasi modul per tenant / company (CORE-MOD-02, ADR 0012 §3). Data konfigurasi, tanpa DDL."""

from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column

NOT_DELETED = text("deleted_at IS NULL")


class TenantModule(BaseRecord, Base):
    """`company_id` NULL = baris level tenant; terisi = override company (hanya boleh membatasi)."""

    __tablename__ = "tenant_modules"
    __table_args__ = (
        # Pengaturan: ikut hilang saat induknya dihapus permanen (ADR 0013 §5, #323).
        tenant_fk("companies", "company_id", ondelete="CASCADE"),
        # NULLS NOT DISTINCT (PG 15+): satu baris tenant-level per modul.
        Index(
            "uq_tenant_modules_scope",
            "tenant_id",
            "module_key",
            "company_id",
            unique=True,
            postgresql_where=NOT_DELETED,
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("source IN ('manual', 'plan')", name="source"),
    )

    module_key: Mapped[str] = mapped_column(String(32))
    company_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean)
    # Asal keputusan: `manual` (admin tenant) atau `plan` (paket/langganan; pemetaan ditunda).
    source: Mapped[str] = mapped_column(String(8), server_default=text("'manual'"))
