"""Model autentikasi — semua tabel GLOBAL (tanpa tenant_id/RLS; ADR 0004 §5, ADR 0006 §1).

Identitas user bersifat global (satu email = satu akun lintas tenant); keanggotaan tenant & role
menyusul di CORE-IAM-01/03. Hak role `app_runtime` diatur di migrasi 0003: tanpa DELETE kecuali
`auth_throttles`; `security_events` hanya SELECT + INSERT (append-only dari aplikasi).
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import uuid7

REVOKE_REASONS = (
    "logout",
    "revoked",
    "token_reuse",
    "password_reset",
    "user_disabled",
    "mfa_changed",
)


def _now_column() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("locale IS NULL OR locale IN ('id', 'en')", name="locale"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    # Dinormalisasi aplikasi (strip + lowercase) sebelum disimpan/dicari.
    email: Mapped[str] = mapped_column(String(254), unique=True)
    full_name: Mapped[str] = mapped_column(String(200), server_default=text("''"))
    password_hash: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    # Terisi bila pemilik akun terbukti bisa membaca email itu (ADR 0006 §6). NULL = akun dibuat
    # lewat tautan undangan yang disalin; pembuatnya mungkin bukan pemilik alamatnya.
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Kebijakan MFA per user (ADR 0007); dibaca lewat `mfa_required_for` (P1-05: aturan role).
    mfa_required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Preferensi profil; NULL = pakai default company/browser.
    locale: Mapped[str | None] = mapped_column(String(10))
    timezone: Mapped[str | None] = mapped_column(String(64))
    # Terisi selama ada foto di `user_photos`; juga penanda versi foto bagi klien.
    photo_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _now_column()


class UserPhoto(Base):
    """Foto profil (JPEG tanpa metadata). Tabel sendiri: baris `users` dibaca di tiap permintaan."""

    __tablename__ = "user_photos"
    __table_args__ = (CheckConstraint("octet_length(data) <= 102400", name="size"),)

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    data: Mapped[bytes] = mapped_column(LargeBinary)


class AuthSession(Base):
    """Satu login = satu sesi = satu keluarga refresh token (CORE-IAM-06)."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index(
            "ix_auth_sessions_active_tenant_id",
            "active_tenant_id",
            postgresql_where=text("active_tenant_id IS NOT NULL"),
        ),
        CheckConstraint(
            "revoked_reason IS NULL OR revoked_reason IN "
            "('logout', 'revoked', 'token_reuse', 'password_reset', 'user_disabled', "
            "'mfa_changed')",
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
    # True = sesi lahir dari login yang lolos faktor kedua (klaim `amr` mencakup "otp").
    mfa_verified: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Tenant aktif sesi (penunjuk klaim `tid`; ADR 0008 §4). Bukan `tenant_id`: tabel ini global.
    # Keanggotaan dicek ulang saat token diterbitkan; tidak lagi member → di-NULL-kan (fail-closed).
    active_tenant_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("tenants.id", ondelete="SET NULL")
    )
    # Indeks parsial di `__table_args__` (migrasi 0008).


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


class Signup(Base):
    """Pendaftaran mandiri (ADR 0022): token sekali pakai (hash saja), lalu jejak hasilnya."""

    __tablename__ = "auth_signups"
    __table_args__ = (
        CheckConstraint(
            "industry IS NULL OR industry IN "
            "('trading', 'retail_fnb', 'services', 'manufacturing')",
            name="industry",
        ),
        Index(
            "uq_auth_signups_pending_email",
            "email",
            unique=True,
            postgresql_where=text("used_at IS NULL"),
        ),
        Index(
            "ix_auth_signups_created_tenant_id",
            "created_tenant_id",
            postgresql_where=text("created_tenant_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    email: Mapped[str] = mapped_column(String(254))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    created_at: Mapped[datetime] = _now_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Pilihan template industri (PRD §12); dipakai setelah templatnya ada.
    industry: Mapped[str | None] = mapped_column(String(20))
    # Bukan `tenant_id`: tabel ini global, seperti `auth_sessions.active_tenant_id`.
    created_tenant_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("tenants.id", ondelete="SET NULL")
    )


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


class UserMfa(Base):
    """Faktor TOTP user (ADR 0007). Secret terenkripsi AES-256-GCM (AAD = konteks + user_id).

    `enabled_at` terisi = MFA aktif. `pending_secret_enc` = secret setup yang belum diaktifkan.
    `last_used_step` = langkah waktu TOTP terakhir yang diterima (anti replay).
    """

    __tablename__ = "user_mfa"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    pending_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_step: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _now_column()


class MfaRecoveryCode(Base):
    """Hanya hash kode pemulihan; `used_at` terisi = sudah dipakai / dibatalkan (tanpa DELETE)."""

    __tablename__ = "mfa_recovery_codes"
    __table_args__ = (UniqueConstraint("user_id", "code_hash"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[bytes] = mapped_column(LargeBinary(32))
    created_at: Mapped[datetime] = _now_column()
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MfaChallenge(Base):
    """Tantangan login MFA: token acak (hash SHA-256), TTL 5 menit, sekali pakai, maks. 5 salah."""

    __tablename__ = "mfa_challenges"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    client: Mapped[str] = mapped_column(String(10), server_default=text("'web'"))
    ip_address: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str] = mapped_column(String(500), server_default=text("''"))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    # Tenant yang diminta saat login (ADR 0008 §4); keanggotaan dicek ulang saat token diterbitkan.
    requested_tenant_id: Mapped[UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = _now_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
