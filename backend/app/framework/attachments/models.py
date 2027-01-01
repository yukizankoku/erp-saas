"""Model `Attachment` (CORE-ATT-01): lampiran polimorfik pada record mana pun (ADR 0009)."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import BaseRecord

STATUS_PENDING = "pending"
STATUS_READY = "ready"
STATUS_REJECTED = "rejected"


class Attachment(BaseRecord, Base):
    """`parent_model` = kunci registry `ParentAccessChecker`; `parent_id` tanpa FK (polimorfik).

    Integritas induk dijaga service (checker memuat induk lewat repository tenant-scoped).
    """

    __tablename__ = "attachments"
    # Audit (ADR 0010 §6): kunci storage, nama file & hash tak ditulis nilainya ke audit_log.
    __audit_redact__: ClassVar[frozenset[str]] = frozenset(
        {"storage_key", "external_key", "filename", "sha256"}
    )
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="RESTRICT"),
        CheckConstraint("size_bytes > 0", name="size_positive"),
        CheckConstraint("status IN ('pending', 'ready', 'rejected')", name="status"),
        CheckConstraint(
            "status <> 'ready' OR (content_type IS NOT NULL AND sha256 IS NOT NULL)",
            name="ready_has_metadata",
        ),
        Index("ix_attachments_tenant_id_parent", "tenant_id", "parent_model", "parent_id"),
        Index("ix_attachments_tenant_id_status", "tenant_id", "status"),
        Index(
            "ix_attachments_tenant_id_cleanup",
            "tenant_id",
            "id",
            postgresql_where=text("status = 'rejected' AND objects_deleted_at IS NULL"),
        ),
        Index(
            "ix_attachments_tenant_id_upload_sweep",
            "tenant_id",
            "id",
            postgresql_where=text("status = 'ready' AND upload_deleted_at IS NULL"),
        ),
        Index(
            "ix_attachments_tenant_id_external_key",
            "tenant_id",
            "external_key",
            postgresql_where=text("external_key IS NOT NULL"),
        ),
        Index(
            "uq_attachments_tenant_id_storage_key",
            "tenant_id",
            "storage_key",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    parent_model: Mapped[str] = mapped_column(String(64))
    parent_id: Mapped[UUID] = mapped_column(Uuid)
    storage_key: Mapped[str] = mapped_column(String(512))
    filename: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    content_type: Mapped[str | None] = mapped_column(String(127))  # hasil deteksi, bukan klien
    sha256: Mapped[str | None] = mapped_column(String(64))
    uploaded_by: Mapped[UUID] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"))
    reject_reason: Mapped[str | None] = mapped_column(String(64))
    # Sejak kapan berkasnya tampil; dibandingkan dengan persetujuan terakhir (ADR 0009, #319).
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Diisi GC setelah objek baris `rejected` pasti hilang dan tak bisa diunggah ulang.
    objects_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Diisi GC setelah sisa `<id>.upload` baris `ready` dihapus (URL unggahnya sudah mati).
    upload_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Baris tiket unggah luar skema (mis. logo): kunci objek yang belum dipasang. Dikosongkan saat
    # dipasang; bila tiketnya kedaluwarsa, GC menghapus objeknya (#247).
    external_key: Mapped[str | None] = mapped_column(String(512))
