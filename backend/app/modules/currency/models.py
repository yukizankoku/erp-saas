"""Model mata uang (tabel GLOBAL) & kurs per tanggal (tenant) — ADR 0016."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column

NOT_DELETED = text("deleted_at IS NULL")
RATE_TYPES = ("transaction", "tax")
RATE_SOURCES = ("manual", "import")


class Currency(Base):
    """Referensi ISO 4217. Global: role runtime hanya SELECT (migrasi 0014); tulis oleh owner."""

    __tablename__ = "currencies"
    __table_args__ = (
        CheckConstraint("code ~ '^[A-Z]{3}$'", name="code"),
        CheckConstraint("minor_unit BETWEEN 0 AND 4", name="minor_unit"),
    )

    code: Mapped[str] = mapped_column(String(3), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    minor_unit: Mapped[int] = mapped_column(SmallInteger)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExchangeRate(BaseRecord, Base):
    """Kurs 1 `from_currency` = `rate` `to_currency` pada `rate_date`. company NULL = level tenant.

    `rate_type`: `transaction` (kurs transaksi) / `tax` (kurs pajak, terpisah — PRD §7.15).
    Tanpa `__scope_columns__`: baris tenant-wide harus terbaca semua user; scope company
    ditegakkan service (`CurrencyService`).
    """

    __tablename__ = "exchange_rates"
    __table_args__ = (
        # Pengaturan: ikut hilang saat induknya dihapus permanen (ADR 0013 §5, #323).
        tenant_fk("companies", "company_id", ondelete="CASCADE"),
        # NULLS NOT DISTINCT (PG 15+): satu kurs tenant-wide per (pasangan, jenis, tanggal).
        Index(
            "uq_exchange_rates_scope",
            "tenant_id",
            "company_id",
            "from_currency",
            "to_currency",
            "rate_type",
            "rate_date",
            unique=True,
            postgresql_where=NOT_DELETED,
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "ix_exchange_rates_lookup",
            "tenant_id",
            "from_currency",
            "to_currency",
            "rate_type",
            "rate_date",
        ),
        CheckConstraint("rate_type IN ('transaction', 'tax')", name="rate_type"),
        CheckConstraint("source IN ('manual', 'import')", name="source"),
        CheckConstraint("rate > 0", name="rate_positive"),
        CheckConstraint("from_currency <> to_currency", name="distinct_pair"),
    )

    company_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    from_currency: Mapped[str] = mapped_column(String(3), ForeignKey("currencies.code"))
    to_currency: Mapped[str] = mapped_column(String(3), ForeignKey("currencies.code"))
    rate_date: Mapped[date] = mapped_column(Date)
    rate_type: Mapped[str] = mapped_column(String(12), server_default=text("'transaction'"))
    rate: Mapped[Decimal] = mapped_column(Numeric(20, 10))
    source: Mapped[str] = mapped_column(String(8), server_default=text("'manual'"))
