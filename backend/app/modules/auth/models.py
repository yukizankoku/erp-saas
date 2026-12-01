"""Model autentikasi — semua tabel GLOBAL (tanpa tenant_id/RLS; ADR 0004 §5, ADR 0006 §1).

Identitas user bersifat global (satu email = satu akun lintas tenant); keanggotaan tenant & role
menyusul di CORE-IAM-01/03. Hak role `app_runtime` diatur di migrasi 0003: tanpa DELETE kecuali
`auth_throttles`; `security_events` hanya SELECT + INSERT (append-only dari aplikasi).
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uuid7

REVOKE_REASONS = ("logout", "revoked", "token_reuse", "password_reset", "user_disabled")


def _now_column() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    # Dinormalisasi aplikasi (strip + lowercase) sebelum disimpan/dicari.
    email: Mapped[str] = mapped_column(String(254), unique=True)
    full_name: Mapped[str] = mapped_column(String(200), server_default=text("''"))
    password_hash: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _now_column()


class AuthSession(Base):
    """Satu login = satu sesi = satu keluarga refresh token (CORE-IAM-06)."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        CheckConstraint(
            "revoked_reason IS NULL OR revoked_reason IN "
            "('logout', 'revoked', 'token_reuse', 'password_reset', 'user_disabled')",
            name="revoked_reason",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = _now_column()
    last_used_at: Mapped[datetime] = _now_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(String(30))
    user_agent: Mapped[str] = mapped_column(String(500), server_default=text("''"))
    ip_address: Mapped[str | None] = mapped_column(String(45))


class RefreshToken(Base):
    """Hanya hash SHA-256 yang disimpan. `used_at` terisi = sudah dirotasi (pakai ulang → curi)."""

    __tablename__ = "auth_refresh_tokens"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    session_id: Mapped[UUID] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    created_at: Mapped[datetime] = _now_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordReset(Base):
    """Token reset password sekali pakai berumur pendek (hash SHA-256 saja)."""

    __tablename__ = "auth_password_resets"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    created_at: Mapped[datetime] = _now_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Throttle(Base):
    """Penghitung rate limit (jendela tetap) & lockout progresif. `bucket` = SHA-256 kunci."""

    __tablename__ = "auth_throttles"

    bucket: Mapped[bytes] = mapped_column(LargeBinary(32), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = _now_column()


class SecurityEvent(Base):
    """Log keamanan append-only (PRD §10.2, CORE-AUD-01).

    Tanpa FK ke users: log harus hidup lebih lama dari akunnya.
    """

    __tablename__ = "security_events"
    __table_args__ = (
        Index("ix_security_events_user_id_occurred_at", "user_id", "occurred_at"),
        Index("ix_security_events_occurred_at", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    occurred_at: Mapped[datetime] = _now_column()
    event_type: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[UUID | None] = mapped_column(Uuid)
    session_id: Mapped[UUID | None] = mapped_column(Uuid)
    ip_address: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str] = mapped_column(String(500), server_default=text("''"))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
