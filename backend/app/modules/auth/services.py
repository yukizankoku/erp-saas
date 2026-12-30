"""Service autentikasi (CORE-IAM-02, CORE-IAM-06; ADR 0006).

Semua tabel di sini global (tanpa konteks tenant). Setiap metode publik meng-commit sendiri —
termasuk sebelum melempar error — agar penghitung rate limit/lockout dan log keamanan tetap
tersimpan walau permintaan ditolak. Verifikasi/hash Argon2id dijalankan di thread terpisah.

Respons sengaja tidak membedakan email tak terdaftar, password salah, dan akun nonaktif (sama-sama
`InvalidCredentials`, dengan verifikasi Argon2 tiruan untuk menyamakan waktu). Lockout dihitung per
email — terdaftar atau tidak — sehingga juga tidak menjadi oracle keberadaan akun.
"""

import hashlib
import ipaddress
import logging
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.email_outbox import enqueue_email
from app.core.security.passwords import (
    HasherBusy,
    PasswordPolicyError,
    check_password_policy,
    dummy_verify,
    hash_password,
    hashing_slot,
    needs_rehash,
    rehash_password,
    run_in_hasher,
    verify_password,
)
from app.core.security.tokens import (
    AccessTokenCodec,
    InvalidAccessToken,
    hash_token,
    new_opaque_token,
)
from app.framework.errors import RecordNotFound, TenantAccessDenied
from app.modules.audit.services import record_auth_event
from app.modules.auth.emails import (
    CHANGED_NOTICE_TTL_HOURS,
    PASSWORD_CHANGED,
    PASSWORD_RESET,
)
from app.modules.auth.errors import (
    InvalidCredentials,
    InvalidResetToken,
    PasswordPolicyViolation,
    PhotoNotFound,
    TooManyAttempts,
    Unauthenticated,
)
from app.modules.auth.models import (
    AuthSession,
    MfaChallenge,
    MfaRecoveryCode,
    PasswordReset,
    RefreshToken,
    SecurityEvent,
    Signup,
    Throttle,
    User,
    UserMfa,
    UserPhoto,
)
from app.modules.auth.photos import clean_photo
from app.modules.auth.ports import TenantAccessPort, TenantSummary

# Rate limit jendela tetap: (maks. permintaan, panjang jendela detik) per kunci.
LOGIN_PER_IP = (30, 300)
REFRESH_PER_IP = (120, 300)
RESET_REQUEST_PER_IP = (10, 900)
RESET_REQUEST_PER_EMAIL = (3, 3600)
# Kuota email penyedia dipakai bersama: satu akun tidak boleh menghabiskannya dengan reset.
RESET_REQUEST_PER_MAILBOX_DAILY = (5, 86400)
RESET_CONFIRM_PER_IP = (20, 900)
PHOTO_PER_USER = (20, 3600)

# Lockout progresif: mulai gagal ke-5 beruntun, jeda 30 dtk lalu berlipat dua, maks. 15 menit.
LOCKOUT_THRESHOLD = 5
LOCKOUT_BASE_SECONDS = 30
LOCKOUT_MAX_SECONDS = 900
# Kegagalan yang lebih lama dari ini tidak lagi dihitung "beruntun".
FAILURE_MEMORY = timedelta(hours=24)
# Baris throttle baru boleh dipangkas setelah semua ingatannya lewat + margin aman: ingatan
# terpanjang = FAILURE_MEMORY (kegagalan login), jendela rate limit terpanjang, atau lockout maks.
THROTTLE_PRUNE_MARGIN = timedelta(hours=1)
DEFAULT_PRUNE_BATCH = 500

# Tantangan login MFA (ADR 0007): umur, jatah salah per tantangan.
MFA_CHALLENGE_TTL_SECONDS = 300
MFA_CHALLENGE_MAX_ATTEMPTS = 5

_MAX_LOGIN_PASSWORD_CHARS = 1024  # di atas ini langsung gagal tanpa hashing (anti DoS)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RequestMeta:
    ip_address: str | None
    user_agent: str


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: UUID
    session_id: UUID
    tenant_id: UUID | None = None  # klaim `tid`; hanya penunjuk (keanggotaan dicek per request)
    # True = MFA wajib tetapi belum didaftarkan (klaim `mfa_setup`): endpoint lain harus menolak.
    mfa_setup_required: bool = False
    amr: tuple[str, ...] = ("pwd",)


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    access_token: str
    expires_in: int
    refresh_token: str
    refresh_expires_at: datetime
    user: User
    session_id: UUID
    client: str = "web"


@dataclass(frozen=True, slots=True)
class MfaChallengeIssued:
    """Hasil login saat MFA aktif: belum ada sesi/token, hanya tantangan."""

    token: str
    expires_in: int


def mfa_required_for(user: User) -> bool:
    """Apakah user wajib memakai MFA. Saat ini hanya membaca `users.mfa_required`.

    TODO(P1-05): tambahkan wajib-MFA berbasis role (admin) dan kebijakan seluruh tenant di sini;
    semua pemanggil (login, refresh, guard) sudah lewat fungsi ini.
    """
    return bool(user.mfa_required)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _window_start(now: datetime, window: int) -> datetime:
    epoch = int(now.timestamp())
    return datetime.fromtimestamp(epoch - epoch % window, UTC)


def mailbox_of(email: str) -> str:
    """Kunci batas laju per kotak surat: `a+1@x` = `a@x`, label `+` sampai ke tempat yang sama."""
    local, _, domain = email.rpartition("@")
    return f"{local.split('+')[0]}@{domain}"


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


def ip_rate_key(ip_address: str | None) -> str:
    """Kunci rate limit IP: IPv6 per /64 (satu pelanggan biasanya memegang satu /64)."""
    if not ip_address:
        return "-"
    ip = ipaddress.ip_address(ip_address)
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def _bucket(namespace: str, value: str) -> bytes:
    return hashlib.sha256(f"{namespace}\x00{value}".encode()).digest()


def _now() -> datetime:
    return datetime.now(UTC)


def _seconds_until(moment: datetime, now: datetime) -> int:
    return max(1, math.ceil((moment - now).total_seconds()))


async def hash_new_password(password: str) -> str:
    """Cek kebijakan lalu hash (Argon2 di thread, slot terbatas). Untuk pembuatan akun; panggil di
    luar transaksi agar koneksi tidak tertahan selama hashing."""
    try:
        check_password_policy(password)
    except PasswordPolicyError:
        raise PasswordPolicyViolation() from None
    try:
        with hashing_slot():
            return await run_in_hasher(hash_password, password)
    except HasherBusy:
        raise TooManyAttempts(1) from None


async def create_user(
    session: AsyncSession,
    *,
    email: str,
    password: str | None = None,
    full_name: str = "",
    password_hash: str | None = None,
    locale: str | None = None,
    email_verified: bool = False,
) -> User:
    """Buat user (seed/test, atau undangan dengan `password_hash` jadi). Tidak meng-commit.

    `email_verified` hanya bila pembuatnya terbukti bisa membaca email itu, atau alamatnya dijamin
    platform (seed)."""
    if password is not None:
        try:
            password_hash = await run_in_hasher(hash_password, password)
        except PasswordPolicyError as exc:
            raise PasswordPolicyViolation() from exc
    user = User(
        email=normalize_email(email),
        full_name=full_name,
        locale=locale,
        password_hash=password_hash,
        password_changed_at=_now() if password_hash else None,
        email_verified_at=_now() if email_verified else None,
    )
    session.add(user)
    await session.flush()
    return user


async def is_email_verified(session: AsyncSession, user_id: UUID) -> bool:
    return (
        await session.scalar(select(User.email_verified_at).where(User.id == user_id)) is not None
    )


async def remove_mfa(session: AsyncSession, user_id: UUID, now: datetime) -> bool:
    """Hapus faktor TOTP (juga setup yang belum diaktifkan) dan kode pemulihan; `True` bila MFA
    tadinya aktif. Pemanggil sudah mengunci baris user dan meng-commit."""
    mfa = await session.scalar(select(UserMfa).where(UserMfa.user_id == user_id).with_for_update())
    if mfa is None:
        return False
    was_enabled = mfa.enabled_at is not None
    mfa.secret_enc = None
    mfa.pending_secret_enc = None
    mfa.enabled_at = None
    mfa.last_used_step = None
    mfa.updated_at = now
    await session.execute(
        update(MfaRecoveryCode)
        .where(MfaRecoveryCode.user_id == user_id, MfaRecoveryCode.used_at.is_(None))
        .values(used_at=now)
    )
    return was_enabled


async def restart_account(
    session: AsyncSession, user: User, password_hash: str, now: datetime, *, lang: str
) -> bool:
    """Kata sandi baru dari orang yang membuktikan memegang email akun ini (tautan reset atau
    pendaftaran). Semua sesi dan token reset mati. Bila emailnya baru kali ini terbukti, MFA ikut
    dilepas: mungkin dipasang orang lain yang membuat akunnya lewat tautan undangan (#289,
    keputusan PO); `True` = MFA tadinya aktif. Pemiliknya diberi tahu lewat email. Pemanggil sudah
    mengunci baris user dan meng-commit."""
    await session.execute(
        update(PasswordReset)
        .where(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None))
        .values(used_at=now)
    )
    user.password_hash = password_hash
    user.password_changed_at = now
    user.updated_at = now
    mfa_removed = False
    if user.email_verified_at is None:
        user.email_verified_at = now
        mfa_removed = await remove_mfa(session, user.id, now)
    # Semua sesi lama dicabut: penyerang yang mungkin memegang sesi ikut keluar.
    await session.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now, revoked_reason="password_reset")
    )
    await session.execute(
        delete(Throttle).where(Throttle.bucket == _bucket("login-fail", user.email))
    )
    enqueue_email(
        session,
        template=PASSWORD_CHANGED,
        recipient=user.email,
        params={"lang": lang, "mfa_removed": mfa_removed},
        expires_at=now + timedelta(hours=CHANGED_NOTICE_TTL_HOURS),
    )
    return mfa_removed


async def drop_photo(session: AsyncSession, user: User) -> None:
    """Hapus foto profil. Pemanggil sudah mengunci baris user dan meng-commit."""
    await session.execute(delete(UserPhoto).where(UserPhoto.user_id == user.id))
    user.photo_updated_at = None


class AuthService:
    def __init__(
        self,
        session: AsyncSession,
        codec: AccessTokenCodec,
        settings: Settings,
        tenant_access: TenantAccessPort | None = None,
    ) -> None:
        self.session = session
        self.codec = codec
        self.settings = settings
        # Port keanggotaan tenant milik `iam` (ADR 0008 §1: auth tidak mengimpor iam).
        self.tenant_access = tenant_access

    # ------------------------------------------------------------------ login & token

    async def login(
        self,
        email: str,
        password: str,
        meta: RequestMeta,
        client: str = "web",
        tenant_id: UUID | None = None,
    ) -> IssuedTokens | MfaChallengeIssued:
        # Rate limit IP sebelum memesan slot Argon2: satu IP tidak bisa memenuhi slot sendirian.
        await self._enforce_rate("login-ip", ip_rate_key(meta.ip_address), LOGIN_PER_IP, _now())
        try:
            with hashing_slot():
                return await self._login(email, password, meta, client, tenant_id)
        except HasherBusy:
            await self.session.commit()  # hit rate limit tetap tersimpan
            raise TooManyAttempts(1) from None

    async def _login(
        self, email: str, password: str, meta: RequestMeta, client: str, tenant_id: UUID | None
    ) -> IssuedTokens | MfaChallengeIssued:
        now = _now()
        email = normalize_email(email)
        # Transaksi 1 (pendek, tanpa Argon2): klaim percobaan secara pesimis.
        user = await self.session.scalar(select(User).where(User.email == email))
        user_id = user.id if user is not None else None
        fail_bucket = _bucket("login-fail", email)
        attempt = await self._claim_login_attempt(fail_bucket, now)
        if attempt is None:
            locked_until = await self.session.scalar(
                select(Throttle.locked_until).where(Throttle.bucket == fail_bucket)
            )
            self._log("login.blocked", meta, user_id=user_id, details={"email": mask_email(email)})
            await self.session.commit()
            raise TooManyAttempts(_seconds_until(locked_until or now, now))
        # Lepas kunci baris & koneksi sebelum Argon2 (sekitar 0,1 s.d. 0,4 dtk, 64 MiB).
        await self.session.commit()

        ok = False
        new_hash: str | None = None
        stored_hash = user.password_hash if user is not None else None
        if len(password) <= _MAX_LOGIN_PASSWORD_CHARS:
            if user is not None:
                ok = await run_in_hasher(verify_password, stored_hash, password)
            else:
                await run_in_hasher(dummy_verify, password)
        if ok and stored_hash is not None and needs_rehash(stored_hash):
            new_hash = await run_in_hasher(rehash_password, password)

        # Transaksi 2: muat ulang & kunci user — bisa dinonaktifkan atau password-nya diganti
        # (reset) selama Argon2 berjalan; hasil verifikasi hanya berlaku untuk hash yang sama.
        if ok and user is not None:
            user = await self.session.scalar(
                select(User)
                .where(User.id == user.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            ok = user is not None and user.password_hash == stored_hash
        if not ok or user is None or not user.is_active:
            details = {"email": mask_email(email), "consecutive_failures": attempt}
            self._log("login.failed", meta, user_id=user_id, details=details)
            lock = lockout_seconds(attempt)
            if lock:
                self._log(
                    "login.locked", meta, user_id=user_id, details={**details, "lock_seconds": lock}
                )
            await self.session.commit()
            raise InvalidCredentials()

        await self.session.execute(delete(Throttle).where(Throttle.bucket == fail_bucket))
        if new_hash is not None:
            user.password_hash = new_hash
        mfa_enabled = await self._mfa_enabled(user.id)
        if tenant_id is not None and not mfa_enabled:
            # Sebelum `last_login_at` diubah: tenant ditolak → tidak ada login yang tercatat.
            await self._require_membership(user.id, tenant_id, meta)
        user.last_login_at = now
        user.updated_at = now
        if mfa_enabled:
            # Faktor kedua wajib: tanpa sesi & token sampai `POST /auth/mfa/verify` lolos.
            token = new_opaque_token()
            self.session.add(
                MfaChallenge(
                    user_id=user.id,
                    token_hash=hash_token(token),
                    client=client,
                    requested_tenant_id=tenant_id,  # dicek ulang saat token diterbitkan (verify)
                    ip_address=meta.ip_address,
                    user_agent=meta.user_agent[:500],
                    created_at=now,
                    expires_at=now + timedelta(seconds=MFA_CHALLENGE_TTL_SECONDS),
                )
            )
            self._log("login.mfa_challenge", meta, user_id=user.id)
            await self.session.commit()
            return MfaChallengeIssued(token=token, expires_in=MFA_CHALLENGE_TTL_SECONDS)
        auth_session = AuthSession(
            user_id=user.id,
            created_at=now,
            last_used_at=now,
            expires_at=now + timedelta(days=self.settings.auth_session_max_days),
            user_agent=meta.user_agent[:500],
            ip_address=meta.ip_address,
            mfa_verified=False,
            active_tenant_id=tenant_id,
        )
        self.session.add(auth_session)
        await self.session.flush()
        refresh, refresh_expires = self._new_refresh_token(auth_session, now)
        self._log("login.succeeded", meta, user_id=user.id, session_id=auth_session.id)
        if tenant_id is not None:
            await self._record_tenant_entry(meta, user.id, auth_session.id, tenant_id, via="login")
        await self.session.commit()
        return self._issue(user, auth_session, refresh, refresh_expires, now, mfa_enabled=False)

    async def refresh(self, token: str, meta: RequestMeta) -> IssuedTokens:
        now = _now()
        await self._enforce_rate("refresh-ip", ip_rate_key(meta.ip_address), REFRESH_PER_IP, now)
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

        mfa_enabled = await self._mfa_enabled(user.id)
        if mfa_enabled and not auth_session.mfa_verified:
            # Sesi tanpa faktor kedua padahal MFA kini aktif (mis. login bersamaan dengan aktivasi).
            self._revoke(auth_session, "mfa_changed", now)
            await self.session.commit()
            raise Unauthenticated()
        row.used_at = now
        auth_session.last_used_at = now
        auth_session.ip_address = meta.ip_address
        refresh, refresh_expires = self._new_refresh_token(auth_session, now)
        active_tenant = auth_session.active_tenant_id
        if active_tenant is not None and not await self._is_member(user.id, active_tenant):
            # Fail-closed: bukan lagi member aktif → token tanpa `tid` (bukan error refresh).
            auth_session.active_tenant_id = None
            self._log(
                "tenant.cleared",
                meta,
                user_id=user.id,
                session_id=auth_session.id,
                details={"tenant_id": str(active_tenant), "reason": "membership_lost"},
            )
        await self.session.commit()
        return self._issue(
            user, auth_session, refresh, refresh_expires, now, mfa_enabled=mfa_enabled
        )

    async def authenticate(self, access_token: str) -> Principal:
        """Verifikasi access token + sesi masih aktif + user aktif (pencabutan berlaku langsung)."""
        try:
            claims = self.codec.decode(access_token)
        except InvalidAccessToken:
            raise Unauthenticated() from None
        now = _now()
        found = await self.session.execute(
            select(AuthSession.id, UserMfa.enabled_at, User)
            .join(User, User.id == AuthSession.user_id)
            .outerjoin(UserMfa, UserMfa.user_id == User.id)
            .where(
                AuthSession.id == claims.session_id,
                AuthSession.user_id == claims.user_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
                User.is_active.is_(True),
                # MFA aktif → hanya sesi yang lolos faktor kedua (menutup sesi yang lahir
                # bersamaan dengan aktivasi MFA).
                or_(AuthSession.mfa_verified.is_(True), UserMfa.enabled_at.is_(None)),
            )
        )
        row = found.first()
        if row is None:
            raise Unauthenticated()
        # Status wajib-daftar diturunkan dari DB (bukan klaim JWT): `mfa_required` yang baru
        # dinyalakan berlaku seketika, klaim basi setelah MFA aktif tidak mengunci user.
        mfa_setup = mfa_required_for(row[2]) and row[1] is None
        return Principal(
            user_id=claims.user_id,
            session_id=claims.session_id,
            tenant_id=claims.tenant_id,
            mfa_setup_required=mfa_setup,
            amr=claims.amr,
        )

    async def logout(self, principal: Principal, meta: RequestMeta) -> None:
        auth_session = await self.session.get(
            AuthSession, principal.session_id, with_for_update=True
        )
        revoked = auth_session is not None and auth_session.revoked_at is None
        if auth_session is not None and revoked:
            self._revoke(auth_session, "logout", _now())
            self._log("logout", meta, user_id=principal.user_id, session_id=principal.session_id)
        await (
            self.session.commit()
        )  # pencabutan sesi dulu: kegagalan audit tak boleh membatalkannya
        if revoked:
            await self._audit_logout(principal, meta)

    async def _audit_logout(self, principal: Principal, meta: RequestMeta) -> None:
        # Tenant diketahui (klaim `tid`) → juga ke audit_log tenant; tanpa tenant: hanya
        # security_events (global). Login/login_failed: tenant belum ada (ADR 0010 §5).
        try:
            await record_auth_event(
                self.session,
                "logout",
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
                ip=meta.ip_address,
                user_agent=meta.user_agent,
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            logger.exception(
                "audit: failed to record logout (session already revoked)",
                extra={
                    "event": "audit.write_failed",
                    "audit_action": "logout",
                    "tenant_id": str(principal.tenant_id) if principal.tenant_id else None,
                },
            )

    async def current_user(self, principal: Principal) -> User:
        user = await self.session.get(User, principal.user_id)
        if user is None:
            raise Unauthenticated()
        return user

    async def update_profile(
        self, principal: Principal, changes: dict[str, Any], meta: RequestMeta
    ) -> User:
        """Ubah profil user sendiri (`full_name`, `locale`, `timezone`); hanya kunci yang ada.

        `users` global (bukan BaseRecord): tidak diaudit otomatis; hanya `updated_at` diperbarui.
        Akunnya dikunci dulu: sesi lama tidak boleh menimpa nama pemilik yang baru mengambil alih.
        """
        user = await self._own_user_locked(principal)
        allowed = {"full_name", "locale", "timezone"}
        changed: list[str] = []
        for key, value in changes.items():
            if key in allowed and getattr(user, key) != value:
                setattr(user, key, value)
                changed.append(key)
        if changed:
            user.updated_at = datetime.now(UTC)
            # Hanya nama field (bukan nilai) → tidak ada data pribadi di log keamanan.
            self._log(
                "profile_updated",
                meta,
                user_id=user.id,
                session_id=principal.session_id,
                details={"fields": sorted(changed)},
            )
        await self.session.commit()
        await self.session.refresh(user)
        return user

    async def set_photo(self, principal: Principal, data: bytes, meta: RequestMeta) -> User:
        """Pasang atau ganti foto profil sendiri. `data` dari klien, dibersihkan di sini."""
        photo = clean_photo(data)
        user = await self._own_user_locked(principal)
        await self.session.execute(
            pg_insert(UserPhoto)
            .values(user_id=user.id, data=photo)
            .on_conflict_do_update(index_elements=[UserPhoto.user_id], set_={"data": photo})
        )
        return await self._photo_changed(user, _now(), principal, meta)

    async def remove_photo(self, principal: Principal, meta: RequestMeta) -> User:
        user = await self._own_user_locked(principal)
        if user.photo_updated_at is None:
            await self.session.commit()
            return user
        await drop_photo(self.session, user)
        return await self._photo_changed(user, None, principal, meta)

    async def _own_user_locked(self, principal: Principal) -> User:
        # NO KEY UPDATE: tidak memblokir INSERT ber-FK ke `users` (mis. login).
        user = await self.session.scalar(
            select(User)
            .where(User.id == principal.user_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        # Dicek ulang: sesi bisa dicabut selagi foto masih dikirim atau kunci ini ditunggu.
        live = await self.session.scalar(
            select(AuthSession.id).where(
                AuthSession.id == principal.session_id, AuthSession.revoked_at.is_(None)
            )
        )
        if user is None or not user.is_active or live is None:
            await self.session.commit()
            raise Unauthenticated()
        return user

    async def _photo_changed(
        self, user: User, at: datetime | None, principal: Principal, meta: RequestMeta
    ) -> User:
        user.photo_updated_at = at
        user.updated_at = _now()
        self._log(
            "profile_updated",
            meta,
            user_id=user.id,
            session_id=principal.session_id,
            details={"fields": ["photo"]},
        )
        await self.session.commit()
        await self.session.refresh(user)
        return user

    # ------------------------------------------------------------------ tenant (ADR 0008 §4)

    async def switch_tenant(
        self, principal: Principal, tenant_id: UUID, meta: RequestMeta
    ) -> tuple[str, int]:
        """Pindah tenant aktif sesi ini; kembalikan (access token ber-`tid`, expires_in).

        Refresh token tidak berubah. Gagal (tenant tak ada / bukan member / nonaktif) → 403 identik.
        """
        auth_session = await self.session.get(
            AuthSession, principal.session_id, with_for_update=True
        )
        user = await self.session.get(User, principal.user_id)
        if (
            auth_session is None
            or user is None
            or auth_session.user_id != principal.user_id
            or auth_session.revoked_at is not None
            or auth_session.expires_at <= _now()
        ):
            await self.session.commit()
            raise Unauthenticated()
        await self._require_membership(principal.user_id, tenant_id, meta, auth_session.id)
        previous = auth_session.active_tenant_id  # baris terkunci, bukan klaim token
        auth_session.active_tenant_id = tenant_id
        await self._record_tenant_entry(
            meta, principal.user_id, auth_session.id, tenant_id, via="switch",
            previous=previous,
        )  # fmt: skip
        mfa_enabled = await self._mfa_enabled(user.id)
        await self.session.commit()
        token = self._access_token(user, auth_session, mfa_enabled=mfa_enabled, now=_now())
        return token, self.codec.ttl_seconds

    async def list_tenants(self, principal: Principal) -> list[TenantSummary]:
        """Tenant milik user sendiri (tanpa tenant aktif; lihat `iam.tenant_access`)."""
        return await self._port().list_tenants(self.session, principal)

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

    async def revoke_other_sessions(self, principal: Principal, meta: RequestMeta) -> int:
        """Cabut semua sesi user sendiri selain sesi ini; kembalikan jumlah sesi aktif yang dicabut.

        Urutan kunci: user → sesi (urut id), searah dengan jalur MFA & reset password, sehingga
        tidak deadlock. Refresh/logout hanya memegang satu sesi dan tidak pernah mengunci user.
        """
        # NO KEY UPDATE: serial dengan jalur yang mengunci user, tanpa memblokir INSERT ber-FK.
        await self.session.execute(
            select(User.id).where(User.id == principal.user_id).with_for_update(key_share=True)
        )
        rows = await self.session.scalars(
            select(AuthSession)
            .where(AuthSession.user_id == principal.user_id, AuthSession.revoked_at.is_(None))
            .order_by(AuthSession.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        sessions = list(rows)
        # Dicek ulang di bawah kunci: sesi pemanggil yang baru saja dicabut (mis. oleh panggilan
        # yang sama dari perangkat lain) tidak boleh mencabut sesi yang tersisa.
        if all(s.id != principal.session_id for s in sessions):
            await self.session.commit()
            raise Unauthenticated()
        now = _now()
        count = 0
        for auth_session in sessions:
            if auth_session.id == principal.session_id:
                continue
            count += auth_session.expires_at > now  # hitungan = yang tampil di `list_sessions`
            self._revoke(auth_session, "revoked", now)
        if count:
            self._log(
                "session.revoked_others",
                meta,
                user_id=principal.user_id,
                session_id=principal.session_id,
                details={"count": count},
            )
        await self.session.commit()
        return count

    # ------------------------------------------------------------------ reset password

    async def request_password_reset(self, email: str, meta: RequestMeta, lang: str = "id") -> None:
        """Buat token reset bila akun aktif ada dan antre emailnya di outbox (transaksi yang sama).

        Pemanggil selalu menjawab 202 yang sama."""
        now = _now()
        email = normalize_email(email)
        await self._enforce_rate(
            "reset-ip", ip_rate_key(meta.ip_address), RESET_REQUEST_PER_IP, now
        )
        mailbox = mailbox_of(email)
        # Alias `+` berbagi satu jatah, terpisah dari alamat polosnya (sama dengan pendaftaran).
        kind = "email" if mailbox == email else "alias"
        if await self._over_limit(
            "reset-email", email, RESET_REQUEST_PER_EMAIL, now
        ) or await self._over_limit(
            f"reset-{kind}-day", mailbox, RESET_REQUEST_PER_MAILBOX_DAILY, now
        ):
            await self.session.commit()
            return  # diam-diam (tanpa 429) agar tidak menjadi oracle keberadaan email
        # FOR UPDATE: permintaan paralel untuk user yang sama diserialkan → satu token aktif.
        user = await self.session.scalar(select(User).where(User.email == email).with_for_update())
        if user is None or not user.is_active:
            self._log("password_reset.requested", meta, details={"email": mask_email(email)})
            await self.session.commit()
            return
        # Alamat yang belum terbukti bisa dikarang siapa saja lewat tautan undangan, jadi jatahnya
        # dipakai bersama; juga diam-diam. Tautan yang sudah terkirim tetap berlaku.
        if user.email_verified_at is None and await self._over_limit(
            "reset-unproven-total", "all", (self.settings.unproven_reset_emails_per_day, 86400), now
        ):
            self._log("password_reset.over_limit", meta, user_id=user.id)
            await self.session.commit()
            return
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
        # Token di `params` hanya sementara: ditimpa saat sent/dead/kedaluwarsa (email_outbox).
        enqueue_email(
            self.session,
            template=PASSWORD_RESET,
            recipient=user.email,
            params={
                "token": token,
                "lang": lang,
                "minutes": self.settings.auth_password_reset_ttl_minutes,
            },
            expires_at=expires_at,
        )
        self._log("password_reset.requested", meta, user_id=user.id)
        await self.session.commit()

    async def confirm_password_reset(
        self, token: str, new_password: str, meta: RequestMeta, lang: str = "id"
    ) -> None:
        """Set password baru dari token reset; email pemberitahuan diantre (transaksi sama)."""
        await self._enforce_rate(
            "reset-confirm-ip", ip_rate_key(meta.ip_address), RESET_CONFIRM_PER_IP, _now()
        )
        try:
            with hashing_slot():
                await self._confirm_password_reset(token, new_password, meta, lang)
        except HasherBusy:
            await self.session.commit()
            raise TooManyAttempts(1) from None

    async def _confirm_password_reset(
        self, token: str, new_password: str, meta: RequestMeta, lang: str
    ) -> None:
        now = _now()
        try:
            check_password_policy(new_password)
        except PasswordPolicyError:
            await self.session.commit()
            raise PasswordPolicyViolation() from None
        token_hash = hash_token(token) if len(token) <= 128 else None
        user_id: UUID | None = None
        if token_hash is not None:
            user_id = await self.session.scalar(
                select(PasswordReset.user_id).where(
                    PasswordReset.token_hash == token_hash,
                    PasswordReset.used_at.is_(None),
                    PasswordReset.expires_at > now,
                )
            )
        # Transaksi 1 selesai sebelum Argon2; token dicek ulang dengan kunci di transaksi 2.
        await self.session.commit()
        if user_id is None:
            raise InvalidResetToken()
        new_hash = await run_in_hasher(hash_password, new_password)

        now = _now()
        # User dikunci lebih dulu, sama dengan `request_password_reset`: urutan terbalik = deadlock.
        user = await self.session.get(User, user_id, with_for_update=True)
        row = await self.session.scalar(
            select(PasswordReset).where(PasswordReset.token_hash == token_hash).with_for_update()
        )
        if row is None or row.used_at is not None or row.expires_at <= now:
            await self.session.commit()
            raise InvalidResetToken()
        assert user is not None  # FK
        if not user.is_active:
            await self.session.commit()
            raise InvalidResetToken()

        mfa_removed = await restart_account(self.session, user, new_hash, now, lang=lang)
        self._log("password_reset.completed", meta, user_id=user.id)
        if mfa_removed:
            self._log(
                "mfa.disabled", meta, user_id=user.id, details={"reason": "email_first_verified"}
            )
        await self.session.commit()

    # ------------------------------------------------------------------ internal

    def _port(self) -> TenantAccessPort:
        if self.tenant_access is None:
            raise RuntimeError("tenant access port is not wired (see app.main.create_app)")
        return self.tenant_access

    async def _is_member(self, user_id: UUID, tenant_id: UUID) -> bool:
        return await self._port().is_active_member(
            self.session, user_id=user_id, tenant_id=tenant_id
        )

    async def _require_membership(
        self,
        user_id: UUID,
        tenant_id: UUID,
        meta: RequestMeta,
        session_id: UUID | None = None,
    ) -> None:
        """403 `tenant.access_denied` identik bila bukan member aktif di tenant aktif.

        Peristiwa tersimpan walau ditolak (commit sebelum melempar), seperti metode publik lain.
        """
        if await self._is_member(user_id, tenant_id):
            return
        self._log(
            "tenant.access_denied",
            meta,
            user_id=user_id,
            session_id=session_id,
            details={"tenant_id": str(tenant_id)},
        )
        await self.session.commit()
        raise TenantAccessDenied()

    async def _record_tenant_entry(
        self,
        meta: RequestMeta,
        user_id: UUID,
        session_id: UUID,
        tenant_id: UUID,
        *,
        via: str,
        previous: UUID | None = None,
    ) -> None:
        """Masuk ke tenant (login ber-tenant / MFA verify / switch) — setelah cek keanggotaan.

        Dua jejak: `security_events` global (`tenant.switched`, termasuk tenant asal) dan
        `audit_log` tenant tujuan (aksi `login`, #9 B). Audit ikut transaksi yang menerbitkan
        token: gagal mencatat → login/switch gagal (tidak ada masuk tenant tanpa jejak audit).
        Tenant asal tidak ditulis ke audit tenant tujuan (tidak membocorkan tenant lain).
        """
        details: dict[str, Any] = {"tenant_id": str(tenant_id), "via": via}
        if previous is not None:
            details["from_tenant_id"] = str(previous)
        self._log("tenant.switched", meta, user_id=user_id, session_id=session_id, details=details)
        await record_auth_event(
            self.session,
            "login",
            tenant_id=tenant_id,
            user_id=user_id,
            ip=meta.ip_address,
            user_agent=meta.user_agent,
            details={"via": via},
        )

    async def _mfa_enabled(self, user_id: UUID) -> bool:
        enabled_at = await self.session.scalar(
            select(UserMfa.enabled_at).where(UserMfa.user_id == user_id)
        )
        return enabled_at is not None

    def _issue(
        self,
        user: User,
        auth_session: AuthSession,
        refresh: str,
        refresh_expires: datetime,
        now: datetime,
        *,
        mfa_enabled: bool,
        client: str = "web",
    ) -> IssuedTokens:
        return IssuedTokens(
            access_token=self._access_token(user, auth_session, mfa_enabled=mfa_enabled, now=now),
            expires_in=self.codec.ttl_seconds,
            refresh_token=refresh,
            refresh_expires_at=refresh_expires,
            user=user,
            session_id=auth_session.id,
            client=client,
        )

    def _access_token(
        self, user: User, auth_session: AuthSession, *, mfa_enabled: bool, now: datetime
    ) -> str:
        return self.codec.issue(
            user.id,
            auth_session.id,
            now=now,
            tenant_id=auth_session.active_tenant_id,
            amr=("pwd", "otp") if auth_session.mfa_verified else ("pwd",),
            mfa_setup=mfa_required_for(user) and not mfa_enabled,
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

    async def _claim_login_attempt(self, bucket: bytes, now: datetime) -> int | None:
        """Hitung satu percobaan login SEBELUM verifikasi; None = email sedang terkunci.

        Upsert mengunci baris bucket sampai commit, dan kunci (`locked_until`) dipasang di transaksi
        yang sama begitu ambang tercapai. Permintaan paralel menunggu baris itu lalu melihat kunci
        → tepat satu verifikasi per siklus kunci (review Security #4). Login berhasil menghapus
        bucket; kegagalan tidak perlu menulis lagi.
        """
        stale = now - FAILURE_MEMORY
        attempt = await self.session.scalar(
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
                where=or_(Throttle.locked_until.is_(None), Throttle.locked_until <= now),
            )
            .returning(Throttle.count)
        )
        if attempt is None:
            return None
        attempt = int(attempt)
        lock = lockout_seconds(attempt)
        if lock:
            await self.session.execute(
                update(Throttle)
                .where(Throttle.bucket == bucket)
                .values(locked_until=now + timedelta(seconds=lock))
            )
        return attempt

    async def _over_limit(
        self, namespace: str, value: str, rule: tuple[int, int], now: datetime
    ) -> datetime | None:
        return await _count_hit(self.session, namespace, value, rule, now)

    async def enforce_rate(
        self, namespace: str, value: str, rule: tuple[int, int], *, commit: bool = True
    ) -> None:
        """Batas laju untuk modul lain (mis. undangan). Jendela `rule` ≤ `FAILURE_MEMORY`
        (pemangkasan). `commit`: hit langsung disimpan, jadi percobaan yang gagal pun dihitung;
        tanpa itu hit ikut transaksi pemanggil, yang belum boleh menulis hal lain (batas yang
        terlampaui di-commit sebelum galat dilempar)."""
        await self._enforce_rate(namespace, value, rule, _now())
        if commit:
            await self.session.commit()

    async def check_rate(self, namespace: str, value: str, rule: tuple[int, int]) -> None:
        """Tolak bila batas `enforce_rate` untuk kunci ini sudah habis, tanpa mencatat hit."""
        limit, window = rule
        now = _now()
        window_start = _window_start(now, window)
        used = await self.session.scalar(
            select(Throttle.count).where(
                Throttle.bucket == _bucket(namespace, value), Throttle.window_start == window_start
            )
        )
        if used is not None and used >= limit:
            raise TooManyAttempts(_seconds_until(window_start + timedelta(seconds=window), now))

    async def _enforce_rate(
        self, namespace: str, value: str, rule: tuple[int, int], now: datetime
    ) -> None:
        window_end = await self._over_limit(namespace, value, rule, now)
        if window_end is not None:
            await self.session.commit()
            raise TooManyAttempts(_seconds_until(window_end, now))


async def _count_hit(
    session: AsyncSession, namespace: str, value: str, rule: tuple[int, int], now: datetime
) -> datetime | None:
    """Catat satu hit; kembalikan akhir jendela bila batas terlampaui, selain itu None."""
    limit, window = rule
    window_start = _window_start(now, window)
    count = await session.scalar(
        pg_insert(Throttle)
        .values(
            bucket=_bucket(namespace, value), count=1, window_start=window_start, updated_at=now
        )
        .on_conflict_do_update(
            index_elements=[Throttle.bucket],
            set_={
                "count": case((Throttle.window_start == window_start, Throttle.count + 1), else_=1),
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


async def within_rate(
    session: AsyncSession, namespace: str, value: str, rule: tuple[int, int]
) -> bool:
    """Catat satu hit di transaksi pemanggil; False bila batasnya terlampaui. Seperti
    `enforce_rate`, tetapi tanpa galat dan tanpa commit: untuk job yang punya jalan lain."""
    return await _count_hit(session, namespace, value, rule, _now()) is None


async def read_photo(session: AsyncSession, user_id: UUID) -> bytes:
    """Foto profil seorang user. API publik: pemanggil yang memeriksa hak melihatnya."""
    data = await session.scalar(select(UserPhoto.data).where(UserPhoto.user_id == user_id))
    if data is None:
        raise PhotoNotFound()
    return data


def throttle_retention() -> timedelta:
    """Umur minimum (sejak aktivitas terakhir) sebelum baris throttle layak dipangkas."""
    from app.modules.auth.mfa_service import MFA_MANAGE_PER_IP, MFA_VERIFY_PER_IP  # siklus impor

    windows = (
        MFA_VERIFY_PER_IP[1],
        MFA_MANAGE_PER_IP[1],
        LOGIN_PER_IP[1],
        REFRESH_PER_IP[1],
        RESET_REQUEST_PER_IP[1],
        RESET_REQUEST_PER_EMAIL[1],
        RESET_REQUEST_PER_MAILBOX_DAILY[1],
        RESET_CONFIRM_PER_IP[1],
    )
    longest = max(
        FAILURE_MEMORY, timedelta(seconds=max(windows)), timedelta(seconds=LOCKOUT_MAX_SECONDS)
    )
    return longest + THROTTLE_PRUNE_MARGIN


async def prune_auth_throttles(
    session: AsyncSession, now: datetime | None = None, batch_size: int = DEFAULT_PRUNE_BATCH
) -> int:
    """Hapus paling banyak `batch_size` baris `auth_throttles` yang sudah kedaluwarsa sepenuhnya.

    Kedaluwarsa = aktivitas terakhir (`updated_at`) DAN awal jendela lebih tua dari
    `throttle_retention()` (>= ingatan terpanjang + margin) DAN tidak ada lockout yang masih
    berlaku maupun baru lewat < margin. Baris yang dipangkas setara dengan baris yang akan direset
    oleh logika klaim/jendela, jadi lockout tidak dapat dilepas lebih awal. Idempoten; baris yang
    sedang dikunci transaksi lain dilewati (SKIP LOCKED). Pemanggil yang melakukan commit.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    moment = now or _now()
    cutoff = moment - throttle_retention()
    victims = (
        select(Throttle.bucket)
        .where(
            Throttle.updated_at < cutoff,
            Throttle.window_start < cutoff,
            or_(
                Throttle.locked_until.is_(None),
                Throttle.locked_until < moment - THROTTLE_PRUNE_MARGIN,
            ),
        )
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    result = await session.execute(
        delete(Throttle).where(Throttle.bucket.in_(victims)).returning(Throttle.bucket)
    )
    return len(result.fetchall())


async def prune_expired_signups(
    session: AsyncSession, batch_size: int = DEFAULT_PRUNE_BATCH
) -> int:
    """Hapus email pendaftar yang tidak pernah menyelesaikan pendaftarannya, sehari setelah
    tautannya kedaluwarsa (ADR 0022). Yang selesai disimpan. Pemanggil yang melakukan commit."""
    victims = (
        select(Signup.id)
        .where(Signup.used_at.is_(None), Signup.expires_at < _now() - timedelta(days=1))
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    result = await session.execute(
        delete(Signup).where(Signup.id.in_(victims)).returning(Signup.id)
    )
    return len(result.fetchall())


async def purge_expired_auth_rows(session: AsyncSession, *, now: datetime | None = None) -> None:
    """Pemangkasan berkala (cron, role owner): throttle & tantangan MFA basi. Sesi disimpan."""
    moment = now or _now()
    while await prune_auth_throttles(session, moment, DEFAULT_PRUNE_BATCH) == DEFAULT_PRUNE_BATCH:
        pass
    await session.execute(
        delete(MfaChallenge).where(MfaChallenge.expires_at < moment - timedelta(days=1))
    )
