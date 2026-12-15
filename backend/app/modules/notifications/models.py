"""Model notifikasi (CORE-NTF-01/02/04, ADR 0017). Semua tabel tenant (BaseRecord + RLS FORCE)."""

from datetime import datetime, time
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Time,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import BaseRecord

NOT_DELETED = text("deleted_at IS NULL")
CHANNELS = ("in_app", "email")


class Notification(BaseRecord, Base):
    """Satu notifikasi in-app untuk satu user. Hanya pemilik (`user_id`) yang boleh melihatnya."""

    __tablename__ = "notifications"
    # Volume tinggi & tiap "tandai dibaca" = UPDATE: tak diaudit (noise), seperti counter penomoran.
    __audit_disabled__: ClassVar[bool] = True
    __table_args__ = (
        # Daftar per user (kursor id UUIDv7 menurun) dan hitung belum dibaca.
        Index("ix_notifications_tenant_id_user_id_id", "tenant_id", "user_id", "id"),
        Index(
            "ix_notifications_tenant_id_user_id_unread",
            "tenant_id",
            "user_id",
            postgresql_where=text("read_at IS NULL AND deleted_at IS NULL"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="RESTRICT"))
    event_type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    link: Mapped[str | None] = mapped_column(String(500))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationPreference(BaseRecord, Base):
    """Preferensi per user x jenis event x kanal. Tanpa baris = default dari registry."""

    __tablename__ = "notification_preferences"
    __table_args__ = (
        CheckConstraint("channel IN ('in_app', 'email')", name="channel"),
        Index(
            "uq_notification_preferences_scope",
            "tenant_id",
            "user_id",
            "event_type",
            "channel",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="RESTRICT"))
    event_type: Mapped[str] = mapped_column(String(64))
    channel: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(Boolean)


class NotificationSettings(BaseRecord, Base):
    """Jam tenang per user (waktu lokal `timezone`; NULL = Asia/Jakarta). Satu baris per user."""

    __tablename__ = "notification_settings"
    __table_args__ = (
        CheckConstraint(
            "(quiet_start IS NULL) = (quiet_end IS NULL)", name="quiet_hours_both_or_none"
        ),
        Index(
            "uq_notification_settings_user",
            "tenant_id",
            "user_id",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="RESTRICT"))
    quiet_start: Mapped[time | None] = mapped_column(Time)
    quiet_end: Mapped[time | None] = mapped_column(Time)
    timezone: Mapped[str | None] = mapped_column(String(64))
