"""Model approval engine (ADR 0018 §2): definisi alur, instance, dan log aksi."""

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column
from app.modules.iam import models as _iam_models  # noqa: F401  (FK membership/role)
from app.modules.org import models as _org_models  # noqa: F401  (FK companies)

NOT_DELETED = text("deleted_at IS NULL")
NIL_UUID = "00000000-0000-0000-0000-000000000000"

VERSION_STATUSES = ("draft", "published", "retired")
APPROVER_TYPES = ("user", "role", "position", "supervisor")
REQUEST_STATUSES = ("pending", "approved", "rejected", "returned", "cancelled")
ACTIONS = ("submit", "approve", "reject", "return", "comment", "cancel")
MAX_COMMENT = 2000


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class ApprovalFlow(BaseRecord, Base):
    __tablename__ = "approval_flows"
    __table_args__ = (
        # Pengaturan: ikut hilang saat induknya dihapus permanen (ADR 0013 §5, #323).
        tenant_fk("companies", "company_id", ondelete="CASCADE"),
        Index(
            "uq_approval_flows_scope",
            "tenant_id",
            "document_type",
            text(f"COALESCE(company_id, '{NIL_UUID}'::uuid)"),
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
    )

    document_type: Mapped[str] = mapped_column(String(64))
    company_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    name: Mapped[str] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class ApprovalFlowVersion(BaseRecord, Base):
    __tablename__ = "approval_flow_versions"
    __table_args__ = (
        tenant_fk("approval_flows", "flow_id", ondelete="CASCADE"),
        CheckConstraint(_in("status", VERSION_STATUSES), name="status"),
        Index(
            "uq_approval_flow_versions_flow_id_version_no",
            "tenant_id",
            "flow_id",
            "version_no",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "uq_approval_flow_versions_flow_id_published",
            "tenant_id",
            "flow_id",
            unique=True,
            postgresql_where=text("status = 'published' AND deleted_at IS NULL"),
        ),
    )

    flow_id: Mapped[UUID] = tenant_fk_column()
    version_no: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), server_default=text("'draft'"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[UUID | None] = mapped_column(Uuid)


class ApprovalFlowRoute(BaseRecord, Base):
    __tablename__ = "approval_flow_routes"
    __table_args__ = (
        tenant_fk("approval_flow_versions", "version_id", ondelete="CASCADE"),
        # Target FK komposit instance: route wajib milik versi yang sama (ADR 0018 §2).
        UniqueConstraint("tenant_id", "version_id", "id"),
        CheckConstraint("priority >= 0", name="priority"),
        Index(
            "uq_approval_flow_routes_version_id_priority",
            "tenant_id",
            "version_id",
            "priority",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "uq_approval_flow_routes_version_id_default",
            "tenant_id",
            "version_id",
            unique=True,
            postgresql_where=text("condition IS NULL AND deleted_at IS NULL"),
        ),
    )

    version_id: Mapped[UUID] = tenant_fk_column()
    priority: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(100))
    # NULL sungguhan, bukan JSON `null`: dipakai indeks unik route default.
    condition: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class ApprovalFlowLevel(BaseRecord, Base):
    __tablename__ = "approval_flow_levels"
    __table_args__ = (
        tenant_fk("approval_flow_routes", "route_id", ondelete="CASCADE"),
        tenant_fk("iam_memberships", "approver_membership_id", ondelete="RESTRICT"),
        tenant_fk("iam_roles", "approver_role_id", ondelete="RESTRICT"),
        CheckConstraint(_in("approver_type", APPROVER_TYPES), name="approver_type"),
        CheckConstraint("level_no >= 1", name="level_no"),
        CheckConstraint(
            "(approver_type = 'user' AND approver_membership_id IS NOT NULL "
            "AND approver_role_id IS NULL AND approver_ref IS NULL) "
            "OR (approver_type = 'role' AND approver_role_id IS NOT NULL "
            "AND approver_membership_id IS NULL AND approver_ref IS NULL) "
            "OR (approver_type IN ('position', 'supervisor') AND approver_ref IS NOT NULL "
            "AND approver_membership_id IS NULL AND approver_role_id IS NULL)",
            name="approver_source",
        ),
        Index(
            "uq_approval_flow_levels_route_id_level_no",
            "tenant_id",
            "route_id",
            "level_no",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
    )

    route_id: Mapped[UUID] = tenant_fk_column()
    level_no: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(100))
    approver_type: Mapped[str] = mapped_column(String(16))
    approver_membership_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    approver_role_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    approver_ref: Mapped[str | None] = mapped_column(String(64))


class ApprovalRequest(BaseRecord, Base):
    """Instance persetujuan satu dokumen. Hanya membaca `route_snapshot` setelah diajukan."""

    __tablename__ = "approval_requests"
    __audit_exclude__: ClassVar[frozenset[str]] = frozenset({"context_snapshot"})
    __purge_exempt__: ClassVar[bool] = True
    __table_args__ = (
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        tenant_fk("approval_flow_versions", "flow_version_id", ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["tenant_id", "flow_version_id", "route_id"],
            [
                "approval_flow_routes.tenant_id",
                "approval_flow_routes.version_id",
                "approval_flow_routes.id",
            ],
            name="fk_approval_requests_route_same_version",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("status", REQUEST_STATUSES), name="status"),
        CheckConstraint("current_level >= 1 AND current_level <= level_count", name="level_range"),
        Index(
            "uq_approval_requests_document_pending",
            "tenant_id",
            "document_type",
            "document_id",
            unique=True,
            postgresql_where=text("status = 'pending' AND deleted_at IS NULL"),
        ),
        Index(
            "ix_approval_requests_tenant_id_document",
            "tenant_id",
            "document_type",
            "document_id",
        ),
    )

    document_type: Mapped[str] = mapped_column(String(64))
    document_id: Mapped[UUID] = mapped_column(Uuid)
    company_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    flow_version_id: Mapped[UUID] = tenant_fk_column()
    route_id: Mapped[UUID] = tenant_fk_column()
    status: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"))
    current_level: Mapped[int] = mapped_column(Integer)
    level_count: Mapped[int] = mapped_column(Integer)
    submitted_by: Mapped[UUID] = mapped_column(Uuid)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Salinan nilai dokumen, bisa berisi data pribadi: tidak ikut ke log audit (ADR 0018 §2).
    context_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    route_snapshot: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )


class ApprovalAction(BaseRecord, Base):
    """Log aksi append-only (hak `app_runtime`: SELECT + INSERT saja)."""

    __tablename__ = "approval_actions"
    __purge_exempt__: ClassVar[bool] = True
    __audit_disabled__: ClassVar[bool] = True
    __table_args__ = (
        tenant_fk("approval_requests", "request_id", ondelete="RESTRICT"),
        CheckConstraint(_in("action", ACTIONS), name="action"),
        CheckConstraint(f"char_length(comment) <= {MAX_COMMENT}", name="comment_length"),
        Index("ix_approval_actions_tenant_id_request_id", "tenant_id", "request_id"),
        Index(
            "uq_approval_actions_tenant_id_idempotency_key",
            "tenant_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    request_id: Mapped[UUID] = tenant_fk_column()
    level_no: Mapped[int | None] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(16))
    actor_user_id: Mapped[UUID] = mapped_column(Uuid)
    comment: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[UUID | None] = mapped_column(Uuid)
