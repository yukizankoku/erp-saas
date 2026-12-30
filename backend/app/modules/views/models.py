"""Saved view pribadi (CORE-UX-01, ADR 0019 §3). Tabel tenant (BaseRecord + RLS FORCE)."""

from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import Boolean, ForeignKey, Index, String, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import BaseRecord


class SavedView(BaseRecord, Base):
    """Tampilan daftar milik satu user untuk satu model. Dihapus permanen (tanpa Recycle Bin)."""

    __tablename__ = "saved_views"
    # Preferensi pribadi: `definition` (dan nama) dapat memuat nilai filter field `personal`, dan
    # log audit tidak bisa diperbaiki belakangan. Karena itu model ini tidak diaudit sama sekali.
    __audit_disabled__: ClassVar[bool] = True
    __table_args__ = (
        Index(
            "uq_saved_views_name",
            "tenant_id",
            "user_id",
            "model_key",
            text("lower(name)"),
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_saved_views_default",
            "tenant_id",
            "user_id",
            "model_key",
            unique=True,
            postgresql_where=text("is_default AND deleted_at IS NULL"),
        ),
        Index("ix_saved_views_user_id", "user_id"),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="RESTRICT"))
    model_key: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(60))
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)
    is_default: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
