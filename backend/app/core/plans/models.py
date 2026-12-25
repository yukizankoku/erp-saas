"""`tenant_plans`: penugasan paket per tenant (ADR 0020 §3). Tabel GLOBAL (tanpa BaseRecord/RLS).

Pola sama dengan `Tenant`: role runtime hanya SELECT (migrasi 0018); tulis lewat role owner/platform
(CLI/job) atau fungsi `platform_start_trial` (SECURITY DEFINER, hanya membuat baris trial baru).
Isolasi baca: service hanya membaca `WHERE tenant_id = require_tenant_id()`.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.plans.catalog import PLAN_CODES, STATUSES


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class TenantPlanAssignment(Base):
    """Satu baris per tenant. Tanpa baris = fail-closed (baca-saja, semua batas 0)."""

    __tablename__ = "tenant_plans"
    __table_args__ = (
        CheckConstraint(_in("plan_code", PLAN_CODES), name="plan_code"),
        CheckConstraint(_in("status", STATUSES), name="status"),
        CheckConstraint("jsonb_typeof(overrides) = 'object'", name="overrides_object"),
        CheckConstraint("status <> 'trial' OR trial_ends_at IS NOT NULL", name="trial_has_end"),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="RESTRICT"), primary_key=True
    )
    plan_code: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(20))
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Subset kunci entitlement; divalidasi saat dibaca (EntitlementService), tak diekspos mentah.
    overrides: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Aktor platform (mis. `platform:<operator>`, `migration:0018`); bukan user tenant.
    updated_by: Mapped[str | None] = mapped_column(Text)
