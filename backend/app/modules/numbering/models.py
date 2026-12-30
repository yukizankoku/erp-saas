"""Model penomoran dokumen (CORE-SEQ-01/02, ADR 0011)."""

from typing import ClassVar
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column

NOT_DELETED = text("deleted_at IS NULL")


class NumberSeries(BaseRecord, Base):
    """Konfigurasi seri. Cabang NULL = seri company; device NULL = bukan seri perangkat (POS)."""

    __tablename__ = "number_series"
    # Scope data (ADR 0008 §6): baris cabang NULL (seri company) butuh scope company penuh.
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id", "branch": "branch_id"}
    __table_args__ = (
        # Pengaturan: ikut hilang saat induknya dihapus permanen (ADR 0013 §5, #323).
        tenant_fk("companies", "company_id", ondelete="CASCADE"),
        # Cabang wajib satu company; branch_id NULL melewati FK (MATCH SIMPLE).
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "branch_id"],
            ["branches.tenant_id", "branches.company_id", "branches.id"],
            name="fk_number_series_branch_same_company",
            ondelete="CASCADE",
        ),
        # NULLS NOT DISTINCT (PG 15+): (…, NULL, …) dua kali = duplikat.
        Index(
            "uq_number_series_scope",
            "tenant_id",
            "company_id",
            "branch_id",
            "doc_type",
            "device_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND active"),
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("reset_period IN ('never', 'yearly', 'monthly')", name="reset_period"),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    branch_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    doc_type: Mapped[str] = mapped_column(String(64))
    pattern: Mapped[str] = mapped_column(String(100))
    reset_period: Mapped[str] = mapped_column(String(8), server_default=text("'never'"))
    gapless: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    device_id: Mapped[str | None] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class NumberSeriesCounter(BaseRecord, Base):
    """Counter per (seri, periode). Tak diaudit: tiap nomor menerbitkan satu UPDATE (noise)."""

    __tablename__ = "number_series_counters"
    __audit_disabled__: ClassVar[bool] = True
    __table_args__ = (
        tenant_fk("number_series", "series_id", ondelete="CASCADE"),
        Index(
            "uq_number_series_counters_tenant_id_series_id_period_key",
            "tenant_id",
            "series_id",
            "period_key",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        CheckConstraint("next_value >= 1", name="next_value_positive"),
    )

    series_id: Mapped[UUID] = tenant_fk_column()
    period_key: Mapped[str] = mapped_column(String(16))
    next_value: Mapped[int] = mapped_column(BigInteger)
