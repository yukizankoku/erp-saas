"""Model akuntansi di luar hasil generate: tanggal kunci periode (ACC-04, ADR 0023 §4)."""

from datetime import date
from typing import ClassVar
from uuid import UUID

from sqlalchemy import CheckConstraint, Date, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column

REASON_MAX = 500


class PeriodLock(BaseRecord, Base):
    """Satu baris per perusahaan: semua tanggal sampai `locked_until` tertutup (NULL = terbuka).
    Riwayat dan alasannya ada di log audit."""

    __tablename__ = "accounting_period_locks"
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __table_args__ = (
        # Pengaturan: ikut hilang saat perusahaannya dihapus permanen (ADR 0013 §5, #323).
        tenant_fk("companies", "company_id", ondelete="CASCADE"),
        Index(
            "uq_accounting_period_locks_company",
            "tenant_id",
            "company_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        CheckConstraint(
            "locked_until = (date_trunc('month', locked_until::timestamp) "
            "+ interval '1 month - 1 day')::date",
            name="month_end",
        ),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    locked_until: Mapped[date | None] = mapped_column(Date)
    reason: Mapped[str | None] = mapped_column(String(REASON_MAX))
