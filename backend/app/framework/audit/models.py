"""Tabel `audit_log` (append-only, partisi bulanan menurut `occurred_at`; ADR 0010).

Bukan `BaseRecord`: baris tak pernah diubah/dihapus aplikasi (`app_runtime` hanya SELECT + INSERT),
tanpa soft delete/versi. PK `(id, occurred_at)` karena kunci partisi wajib ada di setiap unique.
Skema DDL (partisi, RLS per partisi, grants) ada di migrasi 0009 — model ini hanya untuk
autogenerate & query.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Index, PrimaryKeyConstraint, String, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.core.db import Base
from app.core.ids import uuid7
from app.framework.audit.context import SOURCES

ACTIONS: tuple[str, ...] = (
    "create",
    "update",
    "delete",
    "restore",
    "purge",
    "status_change",
    "approve",
    "reject",
    "print",
    "export",
    "import",
    "login",
    "logout",
    "login_failed",
    # Perubahan paket/override oleh platform (ADR 0020 §9; migrasi 0018), aktor `platform:<op>`.
    "plan_change",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        PrimaryKeyConstraint("id", "occurred_at", name="pk_audit_log"),
        CheckConstraint(_in("action", ACTIONS), name="action"),
        CheckConstraint(_in("source", SOURCES), name="source"),
        Index("ix_audit_log_tenant_id_occurred_at", "tenant_id", "occurred_at"),
        Index(
            "ix_audit_log_tenant_id_entity",
            "tenant_id",
            "entity_type",
            "entity_id",
            "occurred_at",
        ),
        Index("ix_audit_log_tenant_id_actor", "tenant_id", "actor_user_id", "occurred_at"),
        {"postgresql_partition_by": "RANGE (occurred_at)"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    actor_user_id: Mapped[UUID | None] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(64))
    entity_id: Mapped[UUID | None] = mapped_column(Uuid)
    company_id: Mapped[UUID | None] = mapped_column(Uuid)
    # update: {field: {"old": .., "new": ..}} (hanya field berubah); create/delete: snapshot.
    changes: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Metadata non-diff (mis. e-mail tersamar login_failed, format export).
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    ip: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(Text)
    request_id: Mapped[str | None] = mapped_column(String(64))
