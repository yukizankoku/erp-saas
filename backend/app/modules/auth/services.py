"""Service autentikasi (CORE-IAM-02, CORE-IAM-06; ADR 0006).

Semua tabel di sini global (tanpa konteks tenant). Setiap metode publik meng-commit sendiri —
termasuk sebelum melempar error — agar penghitung rate limit/lockout dan log keamanan tetap
tersimpan walau permintaan ditolak. Verifikasi/hash Argon2id dijalankan di thread terpisah.

Respons sengaja tidak membedakan email tak terdaftar, password salah, dan akun nonaktif (sama-sama
`InvalidCredentials`, dengan verifikasi Argon2 tiruan untuk menyamakan waktu). Lockout dihitung per
email — terdaftar atau tidak — sehingga juga tidak menjadi oracle keberadaan akun.
"""

import asyncio
import hashlib
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security.passwords import (
    PasswordPolicyError,
    check_password_policy,
    dummy_verify,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.core.security.tokens import (
    AccessTokenCodec,
    InvalidAccessToken,
    hash_token,
    new_opaque_token,
)
from app.framework.errors import RecordNotFound
from app.modules.auth.errors import (
    InvalidCredentials,
    InvalidResetToken,
    PasswordPolicyViolation,
    TooManyAttempts,
    Unauthenticated,
)
from app.modules.auth.models import (
    AuthSession,
    PasswordReset,
    RefreshToken,
    SecurityEvent,
    Throttle,
    User,
)

# Rate limit jendela tetap: (maks. permintaan, panjang jendela detik) per kunci.
LOGIN_PER_IP = (30, 300)
REFRESH_PER_IP = (120, 300)
RESET_REQUEST_PER_IP = (10, 900)
RESET_REQUEST_PER_EMAIL = (3, 3600)
RESET_CONFIRM_PER_IP = (20, 900)

# Lockout progresif: mulai gagal ke-5 beruntun, jeda 30 dtk lalu berlipat dua, maks. 15 menit.
LOCKOUT_THRESHOLD = 5
LOCKOUT_BASE_SECONDS = 30
LOCKOUT_MAX_SECONDS = 900
# Kegagalan yang lebih lama dari ini tidak lagi dihitung "beruntun".
FAILURE_MEMORY = timedelta(hours=24)

_MAX_LOGIN_PASSWORD_CHARS = 1024  # di atas ini langsung gagal tanpa hashing (anti DoS)


@dataclass(frozen=True, slots=True)
class RequestMeta:
    ip_address: str | None
    user_agent: str


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: UUID
    session_id: UUID


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    access_token: str
    expires_in: int
    refresh_token: str
    refresh_expires_at: datetime
    user: User
    session_id: UUID


@dataclass(frozen=True, slots=True)
class ResetTicket:
    token: str
    email: str
    expires_at: datetime


def normalize_email(email: str) -> str:
    return email.strip().lower()


def mask_email(email: str) -> str:
    """`a***@domain` — log keamanan tanpa alamat lengkap (bisa saja berisi password salah ketik)."""
    local, sep, domain = email.partition("@")
    if not sep:
        return "***"
    return f"{local[:1]}***@{domain[:100]}"


def lockout_seconds(consecutive_failures: int) -> int:
    if consecutive_failures < LOCKOUT_THRESHOLD:
        return 0
    exponent = min(consecutive_failures - LOCKOUT_THRESHOLD, 10)
    return int(min(LOCKOUT_BASE_SECONDS * 2**exponent, LOCKOUT_MAX_SECONDS))


def _bucket(namespace: str, value: str) -> bytes:
    return hashlib.sha256(f"{namespace}\x00{value}".encode()).digest()


def _now() -> datetime:
    return datetime.now(UTC)


def _seconds_until(moment: datetime, now: datetime) -> int:
    return max(1, math.ceil((moment - now).total_seconds()))


async def create_user(
    session: AsyncSession, *, email: str, password: str | None, full_name: str = ""
) -> User:
    """Buat user (seed/test; undangan menyusul di CORE-IAM-01). Tidak meng-commit."""
    password_hash = None
    if password is not None:
        try:
            password_hash = await asyncio.to_thread(hash_password, password)
        except PasswordPolicyError as exc:
            raise PasswordPolicyViolation() from exc
    user = User(
        email=normalize_email(email),
        full_name=full_name,
        password_hash=password_hash,
        password_changed_at=_now() if password_hash else None,
    )
    session.add(user)
    await session.flush()
    return user


class AuthService:
    def __init__(self, session: AsyncSession, codec: AccessTokenCodec, settings: Settings) -> None:
        self.session = session
        self.codec = codec
        self.settings = settings

    # ------------------------------------------------------------------ login & token

    async def login(self, email: str, password: str, meta: RequestMeta) -> IssuedTokens:
        now = _now()
        email = normalize_email(email)
        await self._enforce_rate("login-ip", meta.ip_address or "-", LOGIN_PER_IP, now)

        user = await self.session.scalar(select(User).where(User.email == email))
        fail_bucket = _bucket("login-fail", email)
        locked_until = await self.session.scalar(
            select(Throttle.locked_until).where(Throttle.bucket == fail_bucket)
        )
        if locked_until is not None and locked_until > now:
            self._log(
                "login.blocked",
                meta,
                user_id=user.id if user is not None else None,
                details={"email": mask_email(email)},
            )
            await self.session.commit()
            raise TooManyAttempts(_seconds_until(locked_until, now))

        ok = False
        if len(password) <= _MAX_LOGIN_PASSWORD_CHARS:
            if user is not None:
                ok = await asyncio.to_thread(verify_password, user.password_hash, password)
            else:
                await asyncio.to_thread(dummy_verify, password)
        if not ok or user is None or not user.is_active:
            await self._record_login_failure(fail_bucket, email, user, meta, now)
            await self.session.commit()
            raise InvalidCredentials()

        await self.session.execute(delete(Throttle).where(Throttle.bucket == fail_bucket))
        assert user.password_hash is not None
        if needs_rehash(user.password_hash):
            user.password_hash = await asyncio.to_thread(hash_password, password)
        user.last_login_at = now
        user.updated_at = now
        auth_session = AuthSession(
            user_id=user.id,
            created_at=now,
            last_used_at=now,
            expires_at=now + timedelta(days=self.settings.auth_session_max_days),
            user_agent=meta.user_agent[:500],
            ip_address=meta.ip_address,
        )
        self.session.add(auth_session)
        await self.session.flush()
        refresh, refresh_expires = self._new_refresh_token(auth_session, now)
        self._log("login.succeeded", meta, user_id=user.id, session_id=auth_session.id)
        await self.session.commit()
        return self._issue(user, auth_session.id, refresh, refresh_expires, now)

    async def refresh(self, token: str, meta: RequestMeta) -> IssuedTokens:
        now = _now()
        await self._enforce_rate("refresh-ip", meta.ip_address or "-", REFRESH_PER_IP, now)
        # FOR UPDATE: rotasi bersamaan dgn token sama diserialkan → yang kedua = pakai ulang.
        row = await self.session.scalar(
            select(RefreshToken)
            .where(RefreshToken.token_hash == hash_token(token))
            .with_for_update()
        )
        if row is None:
            await self.session.commit()
            raise Unauthenticated()
        auth_session = await self.session.scalar(
            select(AuthSession).where(AuthSession.id == row.session_id).with_for_update()
        )
        assert auth_session is not None  # FK
        if row.used_at is not None:
            # Token lama dipakai ulang → anggap dicuri: cabut seluruh keluarga (sesi).
            if auth_session.revoked_at is None:
                self._revoke(auth_session, "token_reuse", now)
                self._log(
                    "token.reuse_detected",
                    meta,
                    user_id=auth_session.user_id,
                    session_id=auth_session.id,
                )
            await self.session.commit()
            raise Unauthenticated()
        if auth_session.revoked_at is not None or auth_session.expires_at <= now:
            await self.session.commit()
            raise Unauthenticated()
        if row.expires_at <= now:
            await self.session.commit()
            raise Unauthenticated()
        user = await self.session.get(User, auth_session.user_id)
        assert user is not None  # FK
        if not user.is_active:
            self._revoke(auth_session, "user_disabled", now)
            await self.session.commit()
            raise Unauthenticated()

        row.used_at = now
        auth_session.last_used_at = now
        auth_session.ip_address = meta.ip_address
        refresh, refresh_expires = self._new_refresh_token(auth_session, now)
        await self.session.commit()
        return self._issue(user, auth_session.id, refresh, refresh_expires, now)

    async def authenticate(self, access_token: str) -> Principal:
        """Verifikasi access token + sesi masih aktif + user aktif (pencabutan berlaku langsung)."""
        try:
            claims = self.codec.decode(access_token)
        except InvalidAccessToken:
            raise Unauthenticated() from None
        now = _now()
        found = await self.session.scalar(
            select(AuthSession.id)
            .join(User, User.id == AuthSession.user_id)
            .where(
                AuthSession.id == claims.session_id,
                AuthSession.user_id == claims.user_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
                User.is_active.is_(True),
            )
        )
        if found is None:
            raise Unauthenticated()
        return Principal(user_id=claims.user_id, session_id=claims.session_id)

    async def logout(self, principal: Principal, meta: RequestMeta) -> None:
        auth_session = await self.session.get(
            AuthSession, principal.session_id, with_for_update=True
        )
        if auth_session is not None and auth_session.revoked_at is None:
            self._revoke(auth_session, "logout", _now())
            self._log("logout", meta, user_id=principal.user_id, session_id=principal.session_id)
        await self.session.commit()

    async def current_user(self, principal: Principal) -> User:
        user = await self.session.get(User, principal.user_id)
        if user is None:
            raise Unauthenticated()
        return user

    # ------------------------------------------------------------------ sesi & perangkat

    async def list_sessions(self, principal: Principal) -> list[AuthSession]:
        rows = await self.session.scalars(
            select(AuthSession)
            .where(
                AuthSession.user_id == principal.user_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > _now(),
            )
            .order_by(AuthSession.last_used_at.desc())
        )
        return list(rows)

    async def revoke_session(
        self, principal: Principal, session_id: UUID, meta: RequestMeta
    ) -> None:
        """Cabut sesi milik user sendiri. Sesi user lain / tak ada / sudah dicabut → 404."""
        auth_session = await self.session.scalar(
            select(AuthSession)
            .where(
                AuthSession.id == session_id,
                AuthSession.user_id == principal.user_id,
                AuthSession.revoked_at.is_(None),
            )
            .with_for_update()
        )
        if auth_session is None:
            await self.session.commit()
            raise RecordNotFound()
        now = _now()
        self._revoke(auth_session, "revoked", now)
        self._log(
            "session.revoked",
            meta,
            user_id=principal.user_id,
            session_id=principal.session_id,
            details={"revoked_session_id": str(session_id)},
        )
        await self.session.commit()

    # ------------------------------------------------------------------ reset password

    async def request_password_reset(self, email: str, meta: RequestMeta) -> ResetTicket | None:
        """Buat token reset bila akun aktif ada. Pemanggil selalu menjawab 202 yang sama."""
        now = _now()
        email = normalize_email(email)
        await self._enforce_rate("reset-ip", meta.ip_address or "-", RESET_REQUEST_PER_IP, now)
        if await self._over_limit("reset-email", email, RESET_REQUEST_PER_EMAIL, now):
            await self.session.commit()
            return None  # diam-diam (tanpa 429) agar tidak menjadi oracle keberadaan email
        user = await self.session.scalar(select(User).where(User.email == email))
        if user is None or not user.is_active:
            self._log("password_reset.requested", meta, details={"email": mask_email(email)})
            await self.session.commit()
            return None
        # Satu token aktif per user: token lama dimatikan.
        await self.session.execute(
            update(PasswordReset)
            .where(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None))
            .values(used_at=now)
        )
        token = new_opaque_token()
        expires_at = now + timedelta(minutes=self.settings.auth_password_reset_ttl_minutes)
        self.session.add(
            PasswordReset(
                user_id=user.id, token_hash=hash_token(token), created_at=now, expires_at=expires_at
            )
        )
        self._log("password_reset.requested", meta, user_id=user.id)
        await self.session.commit()
        return ResetTicket(token=token, email=user.email, expires_at=expires_at)

    async def confirm_password_reset(
        self, token: str, new_password: str, meta: RequestMeta
    ) -> None:
        now = _now()
        await self._enforce_rate(
            "reset-confirm-ip", meta.ip_address or "-", RESET_CONFIRM_PER_IP, now
        )
        try:
            check_password_policy(new_password)
        except PasswordPolicyError:
            await self.session.commit()
            raise PasswordPolicyViolation() from None
        row = None
        if len(token) <= 128:
            row = await self.session.scalar(
                select(PasswordReset)
                .where(PasswordReset.token_hash == hash_token(token))
                .with_for_update()
            )
        if row is None or row.used_at is not None or row.expires_at <= now:
            await self.session.commit()
            raise InvalidResetToken()
        user = await self.session.get(User, row.user_id, with_for_update=True)
        assert user is not None  # FK
        if not user.is_active:
            await self.session.commit()
            raise InvalidResetToken()

        row.used_at = now
        user.password_hash = await asyncio.to_thread(hash_password, new_password)
        user.password_changed_at = now
        user.updated_at = now
        # Semua sesi lama dicabut: penyerang yang mungkin memegang sesi ikut keluar.
        await self.session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=now, revoked_reason="password_reset")
        )
        await self.session.execute(
            delete(Throttle).where(Throttle.bucket == _bucket("login-fail", user.email))
        )
        self._log("password_reset.completed", meta, user_id=user.id)
        await self.session.commit()

    # ------------------------------------------------------------------ internal

    def _issue(
        self,
        user: User,
        session_id: UUID,
        refresh: str,
        refresh_expires: datetime,
        now: datetime,
    ) -> IssuedTokens:
        return IssuedTokens(
            access_token=self.codec.issue(user.id, session_id, now=now),
            expires_in=self.codec.ttl_seconds,
            refresh_token=refresh,
            refresh_expires_at=refresh_expires,
            user=user,
            session_id=session_id,
        )

    def _new_refresh_token(self, auth_session: AuthSession, now: datetime) -> tuple[str, datetime]:
        token = new_opaque_token()
        expires_at = min(
            now + timedelta(days=self.settings.auth_refresh_token_ttl_days),
            auth_session.expires_at,
        )
        self.session.add(
            RefreshToken(
                session_id=auth_session.id,
                token_hash=hash_token(token),
                created_at=now,
                expires_at=expires_at,
            )
        )
        return token, expires_at

    @staticmethod
    def _revoke(auth_session: AuthSession, reason: str, now: datetime) -> None:
        auth_session.revoked_at = now
        auth_session.revoked_reason = reason

    def _log(
        self,
        event_type: str,
        meta: RequestMeta,
        *,
        user_id: UUID | None = None,
        session_id: UUID | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.session.add(
            SecurityEvent(
                event_type=event_type,
                user_id=user_id,
                session_id=session_id,
                ip_address=meta.ip_address,
                user_agent=meta.user_agent[:500],
                details=details or {},
            )
        )

    async def _record_login_failure(
        self, bucket: bytes, email: str, user: User | None, meta: RequestMeta, now: datetime
    ) -> None:
        stale = now - FAILURE_MEMORY
        failures = await self.session.scalar(
            pg_insert(Throttle)
            .values(bucket=bucket, count=1, window_start=now, updated_at=now)
            .on_conflict_do_update(
                index_elements=[Throttle.bucket],
                set_={
                    "count": case((Throttle.updated_at < stale, 1), else_=Throttle.count + 1),
                    "window_start": case(
                        (Throttle.updated_at < stale, now), else_=Throttle.window_start
                    ),
                    "updated_at": now,
                },
            )
            .returning(Throttle.count)
        )
        assert failures is not None
        user_id = user.id if user is not None else None
        details = {"email": mask_email(email), "consecutive_failures": failures}
        self._log("login.failed", meta, user_id=user_id, details=details)
        lock = lockout_seconds(failures)
        if lock:
            await self.session.execute(
                update(Throttle)
                .where(Throttle.bucket == bucket)
                .values(locked_until=now + timedelta(seconds=lock))
            )
            self._log(
                "login.locked", meta, user_id=user_id, details={**details, "lock_seconds": lock}
            )

    async def _over_limit(
        self, namespace: str, value: str, rule: tuple[int, int], now: datetime
    ) -> datetime | None:
        """Catat satu hit; kembalikan akhir jendela bila batas terlampaui, selain itu None."""
        limit, window = rule
        epoch = int(now.timestamp())
        window_start = datetime.fromtimestamp(epoch - epoch % window, UTC)
        count = await self.session.scalar(
            pg_insert(Throttle)
            .values(
                bucket=_bucket(namespace, value), count=1, window_start=window_start, updated_at=now
            )
            .on_conflict_do_update(
                index_elements=[Throttle.bucket],
                set_={
                    "count": case(
                        (Throttle.window_start == window_start, Throttle.count + 1), else_=1
                    ),
                    "window_start": window_start,
                    "updated_at": now,
                },
            )
            .returning(Throttle.count)
        )
        assert count is not None
        if count > limit:
            return window_start + timedelta(seconds=window)
        return None

    async def _enforce_rate(
        self, namespace: str, value: str, rule: tuple[int, int], now: datetime
    ) -> None:
        window_end = await self._over_limit(namespace, value, rule, now)
        if window_end is not None:
            await self.session.commit()
            raise TooManyAttempts(_seconds_until(window_end, now))


async def purge_expired_auth_rows(session: AsyncSession, *, now: datetime | None = None) -> None:
    """Pemangkasan berkala (cron, role owner): throttle basi. Token/sesi disimpan untuk audit."""
    moment = now or _now()
    await session.execute(
        delete(Throttle).where(
            Throttle.updated_at < moment - FAILURE_MEMORY,
            func.coalesce(Throttle.locked_until, moment) <= moment,
        )
    )
