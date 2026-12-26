"""Service MFA TOTP (CORE-IAM-02, P1-04; ADR 0007).

Seperti `AuthService`, setiap metode publik meng-commit sendiri (termasuk sebelum melempar error)
agar penghitung percobaan & log keamanan tetap tersimpan. Urutan kunci baris selalu
tantangan → user → (sesi pemanggil) → user_mfa → (sesi lain saat activate/disable mencabutnya);
semua jalur yang mengunci lebih dari satu baris memegang kunci user lebih dulu, dan refresh/logout
hanya mengunci satu sesi tanpa user, sehingga tidak ada deadlock.

Percobaan faktor kedua yang salah dihitung per USER (bucket `mfa-fail` di `auth_throttles`, lockout
progresif yang sama dengan login) selain per tantangan (maks. 5) — penyerang yang memegang password
tidak bisa menebak kode lewat tantangan baru berulang kali. Secret TOTP, kode, dan kode pemulihan
tidak pernah masuk log/`security_events`.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import recovery_codes, totp
from app.core.security.field_crypto import FieldCipher
from app.core.security.passwords import (
    HasherBusy,
    dummy_verify,
    hashing_slot,
    run_in_hasher,
    verify_password,
)
from app.core.security.tokens import AccessTokenCodec, hash_token
from app.modules.auth.errors import (
    InvalidMfaChallenge,
    InvalidMfaCode,
    MfaAlreadyEnabled,
    MfaCodeRejected,
    MfaNotEnabled,
    MfaReauthFailed,
    MfaRequiredByPolicy,
    MfaSetupNotStarted,
    TooManyAttempts,
    Unauthenticated,
)
from app.modules.auth.models import (
    AuthSession,
    MfaChallenge,
    MfaRecoveryCode,
    Throttle,
    User,
    UserMfa,
)
from app.modules.auth.ports import TenantAccessPort
from app.modules.auth.services import (
    MFA_CHALLENGE_MAX_ATTEMPTS,
    AuthService,
    IssuedTokens,
    Principal,
    RequestMeta,
    _bucket,
    _now,
    _seconds_until,
    ip_rate_key,
    mfa_required_for,
)

MFA_VERIFY_PER_IP = (30, 300)
MFA_MANAGE_PER_IP = (20, 900)
_MAX_PASSWORD_CHARS = 1024
_MAX_CODE_CHARS = 64


def _secret_aad(user_id: UUID) -> str:
    return f"user_mfa.totp_secret:{user_id}"


def _pending_aad(user_id: UUID) -> str:
    return f"user_mfa.totp_pending_secret:{user_id}"


class MfaService(AuthService):
    def __init__(
        self,
        session: AsyncSession,
        codec: AccessTokenCodec,
        settings: Settings,
        cipher: FieldCipher,
        *,
        clock: Callable[[], float] | None = None,
        tenant_access: TenantAccessPort | None = None,
    ) -> None:
        super().__init__(session, codec, settings, tenant_access)
        self.cipher = cipher
        self._clock = clock  # test: waktu TOTP; None = waktu sistem

    # ------------------------------------------------------------------ login (langkah 2)

    async def verify(
        self,
        mfa_token: str,
        code: str | None,
        recovery_code: str | None,
        meta: RequestMeta,
    ) -> IssuedTokens:
        now = _now()
        await self._enforce_rate(
            "mfa-verify-ip", ip_rate_key(meta.ip_address), MFA_VERIFY_PER_IP, now
        )
        challenge = None
        if len(mfa_token) <= 128:
            challenge = await self.session.scalar(
                select(MfaChallenge)
                .where(MfaChallenge.token_hash == hash_token(mfa_token))
                .with_for_update()
            )
        if (
            challenge is None
            or challenge.used_at is not None
            or challenge.expires_at <= now
            or challenge.attempts >= MFA_CHALLENGE_MAX_ATTEMPTS
        ):
            await self.session.commit()
            raise InvalidMfaChallenge()
        user = await self.session.get(User, challenge.user_id, with_for_update=True)
        mfa = await self._lock_mfa(challenge.user_id)
        if (
            user is None
            or not user.is_active
            or mfa is None
            or mfa.enabled_at is None
            # Tantangan dari password lama tidak berlaku setelah password diganti/di-reset
            # (dicek di bawah kunci user, tanpa membalik urutan kunci; review security #189).
            or (
                user.password_changed_at is not None
                and challenge.created_at < user.password_changed_at
            )
        ):
            challenge.used_at = now
            await self.session.commit()
            raise InvalidMfaChallenge()

        bucket = _bucket("mfa-fail", str(user.id))
        attempt = await self._claim_login_attempt(bucket, now)
        if attempt is None:
            self._log("mfa.blocked", meta, user_id=user.id)
            locked_until = await self._locked_until(bucket)
            await self.session.commit()
            raise TooManyAttempts(_seconds_until(locked_until or now, now))

        method = await self._check_second_factor(user.id, mfa, code, recovery_code, now)
        if method is None:
            challenge.attempts += 1
            if challenge.attempts >= MFA_CHALLENGE_MAX_ATTEMPTS:
                challenge.used_at = now  # jatah habis: login ulang dengan password
            self._log(
                "mfa.failed",
                meta,
                user_id=user.id,
                details={"consecutive_failures": attempt, "challenge_attempts": challenge.attempts},
            )
            await self.session.commit()
            raise InvalidMfaCode()

        await self._clear_failures(bucket)
        challenge.used_at = now
        tenant_id = challenge.requested_tenant_id
        if tenant_id is not None:
            # Dicek ulang saat token diterbitkan; ditolak → 403 identik (tantangan sudah terpakai)
            # dan `last_login_at` tidak diubah.
            await self._require_membership(user.id, tenant_id, meta)
        user.last_login_at = now
        user.updated_at = now
        auth_session = AuthSession(
            user_id=user.id,
            created_at=now,
            last_used_at=now,
            expires_at=now + timedelta(days=self.settings.auth_session_max_days),
            user_agent=meta.user_agent[:500],
            ip_address=meta.ip_address,
            mfa_verified=True,
            active_tenant_id=tenant_id,
        )
        self.session.add(auth_session)
        await self.session.flush()
        refresh, refresh_expires = self._new_refresh_token(auth_session, now)
        if method == "recovery":
            self._log("mfa.recovery_code_used", meta, user_id=user.id, session_id=auth_session.id)
        self._log(
            "login.succeeded",
            meta,
            user_id=user.id,
            session_id=auth_session.id,
            details={"mfa": method},
        )
        if tenant_id is not None:
            await self._record_tenant_entry(meta, user.id, auth_session.id, tenant_id, via="login")
        await self.session.commit()
        return self._issue(
            user, auth_session, refresh, refresh_expires, now,
            mfa_enabled=True, client=challenge.client,
        )  # fmt: skip

    # ------------------------------------------------------------------ pendaftaran

    async def status(self, principal: Principal) -> dict[str, object]:
        user = await self.session.get(User, principal.user_id)
        if user is None:
            raise Unauthenticated()
        mfa = await self.session.get(UserMfa, user.id)
        enabled = mfa is not None and mfa.enabled_at is not None
        remaining = 0
        if enabled:
            remaining = int(
                await self.session.scalar(
                    select(func.count())
                    .select_from(MfaRecoveryCode)
                    .where(MfaRecoveryCode.user_id == user.id, MfaRecoveryCode.used_at.is_(None))
                )
                or 0
            )
        return {
            "enabled": enabled,
            "required": mfa_required_for(user),
            "setup_pending": mfa is not None and mfa.pending_secret_enc is not None and not enabled,
            "enabled_at": mfa.enabled_at if mfa is not None else None,
            "recovery_codes_remaining": remaining,
        }

    async def setup(
        self, principal: Principal, password: str, meta: RequestMeta
    ) -> tuple[str, str]:
        """Mulai pendaftaran: secret baru disimpan terenkripsi sebagai *pending*. Mengulang setup
        menimpa pending sebelumnya. Wajib password saat ini (token curian tak cukup untuk
        mendaftarkan authenticator penyerang). Satu-satunya tempat secret ditampilkan ke user."""
        now = _now()
        user = await self._reauth_password(principal, password, meta)
        mfa = await self._lock_mfa(user.id)
        if mfa is not None and mfa.enabled_at is not None:
            await self.session.commit()
            raise MfaAlreadyEnabled()
        secret = totp.generate_secret()
        encrypted = self.cipher.encrypt(secret, _pending_aad(user.id))
        if mfa is None:
            self.session.add(UserMfa(user_id=user.id, pending_secret_enc=encrypted))
        else:
            mfa.pending_secret_enc = encrypted
            mfa.updated_at = now
        self._log("mfa.setup_started", meta, user_id=user.id, session_id=principal.session_id)
        await self.session.commit()
        uri = totp.provisioning_uri(secret, account=user.email, issuer=self.settings.app_name)
        return secret, uri

    async def activate(
        self, principal: Principal, password: str, code: str, meta: RequestMeta
    ) -> tuple[list[str], str]:
        """Aktifkan MFA dengan kode dari authenticator. Mengembalikan (kode pemulihan, access token
        baru untuk sesi ini). Sesi lain dicabut. Wajib password saat ini."""
        now = _now()
        user = await self._reauth_password(principal, password, meta)
        mfa = await self._lock_mfa(user.id)
        if mfa is not None and mfa.enabled_at is not None:
            await self.session.commit()
            raise MfaAlreadyEnabled()
        if mfa is None or mfa.pending_secret_enc is None:
            await self.session.commit()
            raise MfaSetupNotStarted()
        bucket = _bucket("mfa-fail", str(user.id))
        attempt = await self._claim_login_attempt(bucket, now)
        if attempt is None:
            locked_until = await self._locked_until(bucket)
            await self.session.commit()
            raise TooManyAttempts(_seconds_until(locked_until or now, now))
        secret = self.cipher.decrypt_str(mfa.pending_secret_enc, _pending_aad(user.id))
        step = totp.verify_totp(secret, code[:_MAX_CODE_CHARS], now=self._now_ts())
        if step is None:
            self._log(
                "mfa.activation_failed", meta, user_id=user.id, session_id=principal.session_id
            )
            await self.session.commit()
            raise MfaCodeRejected()

        await self._clear_failures(bucket)
        mfa.secret_enc = self.cipher.encrypt(secret, _secret_aad(user.id))
        mfa.pending_secret_enc = None
        mfa.enabled_at = now
        mfa.last_used_step = step
        mfa.updated_at = now
        codes = await self._replace_recovery_codes(user.id, now)
        await self._revoke_other_sessions(user.id, principal.session_id, now)
        auth_session = await self.session.get(
            AuthSession, principal.session_id, with_for_update=True
        )
        assert auth_session is not None  # sesi sudah divalidasi `authenticate`
        auth_session.mfa_verified = True
        self._log("mfa.enabled", meta, user_id=user.id, session_id=principal.session_id)
        active_tenant = auth_session.active_tenant_id
        if active_tenant is not None and not await self._is_member(user.id, active_tenant):
            auth_session.active_tenant_id = None  # fail-closed, seperti refresh
            self._log(
                "tenant.cleared",
                meta,
                user_id=user.id,
                session_id=auth_session.id,
                details={"tenant_id": str(active_tenant), "reason": "membership_lost"},
            )
        await self.session.commit()
        token = self._access_token(user, auth_session, mfa_enabled=True, now=now)
        return codes, token

    # ------------------------------------------------------------------ kelola (re-auth)

    async def disable(
        self,
        principal: Principal,
        password: str,
        code: str | None,
        recovery_code: str | None,
        meta: RequestMeta,
    ) -> None:
        user, mfa = await self._reauthenticate(principal, password, code, recovery_code, meta)
        now = _now()
        if mfa_required_for(user):
            await self.session.commit()
            raise MfaRequiredByPolicy()
        mfa.secret_enc = None
        mfa.pending_secret_enc = None
        mfa.enabled_at = None
        mfa.last_used_step = None
        mfa.updated_at = now
        await self.session.execute(
            update(MfaRecoveryCode)
            .where(MfaRecoveryCode.user_id == user.id, MfaRecoveryCode.used_at.is_(None))
            .values(used_at=now)
        )
        await self._revoke_other_sessions(user.id, principal.session_id, now)
        self._log("mfa.disabled", meta, user_id=user.id, session_id=principal.session_id)
        await self.session.commit()

    async def regenerate_recovery_codes(
        self,
        principal: Principal,
        password: str,
        code: str | None,
        recovery_code: str | None,
        meta: RequestMeta,
    ) -> list[str]:
        user, _ = await self._reauthenticate(principal, password, code, recovery_code, meta)
        codes = await self._replace_recovery_codes(user.id, _now())
        self._log(
            "mfa.recovery_codes_regenerated", meta, user_id=user.id, session_id=principal.session_id
        )
        await self.session.commit()
        return codes

    # ------------------------------------------------------------------ internal

    def _now_ts(self) -> float | None:
        return self._clock() if self._clock is not None else None

    async def _lock_user(self, user_id: UUID) -> User:
        user = await self.session.scalar(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if user is None or not user.is_active:
            await self.session.commit()
            raise Unauthenticated()
        return user

    async def _lock_mfa(self, user_id: UUID) -> UserMfa | None:
        return await self.session.scalar(
            select(UserMfa)
            .where(UserMfa.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def _clear_failures(self, bucket: bytes) -> None:
        await self.session.execute(delete(Throttle).where(Throttle.bucket == bucket))

    async def _locked_until(self, bucket: bytes) -> datetime | None:
        return await self.session.scalar(
            select(Throttle.locked_until).where(Throttle.bucket == bucket)
        )

    async def _check_second_factor(
        self,
        user_id: UUID,
        mfa: UserMfa,
        code: str | None,
        recovery_code: str | None,
        now: datetime,
    ) -> str | None:
        """ "totp" / "recovery" bila valid (dan dikonsumsi), selain itu None. `mfa` terkunci."""
        if code is not None:
            if mfa.secret_enc is None:
                return None
            secret = self.cipher.decrypt_str(mfa.secret_enc, _secret_aad(user_id))
            step = totp.verify_totp(
                secret,
                code[:_MAX_CODE_CHARS],
                now=self._now_ts(),
                last_used_step=mfa.last_used_step,
            )
            if step is None:
                return None
            mfa.last_used_step = step
            mfa.updated_at = now
            if self.cipher.needs_rotation(mfa.secret_enc):
                mfa.secret_enc = self.cipher.encrypt(secret, _secret_aad(user_id))
            return "totp"
        if recovery_code is not None and len(recovery_code) <= _MAX_CODE_CHARS:
            # Atomik: dua permintaan paralel dengan kode yang sama → hanya satu yang mendapat baris.
            used = await self.session.scalar(
                update(MfaRecoveryCode)
                .where(
                    MfaRecoveryCode.user_id == user_id,
                    MfaRecoveryCode.code_hash == recovery_codes.hash_code(user_id, recovery_code),
                    MfaRecoveryCode.used_at.is_(None),
                )
                .values(used_at=now)
                .returning(MfaRecoveryCode.id)
            )
            return "recovery" if used is not None else None
        return None

    async def _replace_recovery_codes(self, user_id: UUID, now: datetime) -> list[str]:
        await self.session.execute(
            update(MfaRecoveryCode)
            .where(MfaRecoveryCode.user_id == user_id, MfaRecoveryCode.used_at.is_(None))
            .values(used_at=now)
        )
        codes = recovery_codes.generate_codes()
        self.session.add_all(
            MfaRecoveryCode(
                user_id=user_id, code_hash=recovery_codes.hash_code(user_id, c), created_at=now
            )
            for c in codes
        )
        await self.session.flush()
        return codes

    async def _revoke_other_sessions(self, user_id: UUID, keep: UUID, now: datetime) -> None:
        await self.session.execute(
            update(AuthSession)
            .where(
                AuthSession.user_id == user_id,
                AuthSession.id != keep,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoked_reason="mfa_changed")
        )

    async def _recheck_caller_session(
        self, principal: Principal, meta: RequestMeta, now: datetime
    ) -> None:
        """Cek ulang sesi pemanggil di bawah kunci user (urutan user → sesi, sama dengan
        `revoke_other_sessions`). Transaksi di-commit selama Argon2, jadi sesi bisa dicabut atau
        kedaluwarsa di tengah proses; sesi seperti itu tidak boleh menyelesaikan perubahan MFA
        (#189). Gagal → 401 seperti token sesi yang dicabut."""
        auth_session = await self.session.scalar(
            select(AuthSession)
            .where(AuthSession.id == principal.session_id, AuthSession.user_id == principal.user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            auth_session is None
            or auth_session.revoked_at is not None
            or auth_session.expires_at <= now
        ):
            self._log(
                "mfa.reauth_aborted",
                meta,
                user_id=principal.user_id,
                session_id=principal.session_id,
            )
            await self.session.commit()
            raise Unauthenticated()

    async def _reauth_password(
        self, principal: Principal, password: str, meta: RequestMeta
    ) -> User:
        """Re-auth password saja (setup/activate): lockout progresif sendiri (`mfa-pw`). Gagal →
        403 `auth.mfa_reauth_failed`. Mengembalikan user terkunci (transaksi terbuka)."""
        now = _now()
        await self._enforce_rate(
            "mfa-manage-ip", ip_rate_key(meta.ip_address), MFA_MANAGE_PER_IP, now
        )
        # Bucket terpisah dari `mfa-fail` (tebakan TOTP): sukses password tidak boleh mereset
        # penghitung tebakan kode (issue #73).
        bucket = _bucket("mfa-pw", str(principal.user_id))
        if await self._claim_login_attempt(bucket, now) is None:
            locked_until = await self._locked_until(bucket)
            await self.session.commit()
            raise TooManyAttempts(_seconds_until(locked_until or now, now))
        user = await self.session.get(User, principal.user_id)
        if user is None or not user.is_active:
            await self.session.commit()
            raise Unauthenticated()
        stored = user.password_hash
        await self.session.commit()  # tanpa transaksi terbuka selama Argon2 (ADR 0006 §2)
        ok = False
        try:
            with hashing_slot():
                if stored is not None and len(password) <= _MAX_PASSWORD_CHARS:
                    ok = await run_in_hasher(verify_password, stored, password)
                else:
                    await run_in_hasher(dummy_verify, password)
        except HasherBusy:
            raise TooManyAttempts(1) from None
        user = await self._lock_user(principal.user_id)
        await self._recheck_caller_session(principal, meta, _now())
        if not ok or user.password_hash != stored:
            self._log("mfa.reauth_failed", meta, user_id=user.id, session_id=principal.session_id)
            await self.session.commit()
            raise MfaReauthFailed()
        await self._clear_failures(bucket)
        return user

    async def _reauthenticate(
        self,
        principal: Principal,
        password: str,
        code: str | None,
        recovery_code: str | None,
        meta: RequestMeta,
    ) -> tuple[User, UserMfa]:
        """Password DAN faktor kedua. Gagal (salah satu) → 403 identik. Mengembalikan user & mfa
        terkunci (transaksi masih terbuka untuk perubahan pemanggil)."""
        now = _now()
        await self._enforce_rate(
            "mfa-manage-ip", ip_rate_key(meta.ip_address), MFA_MANAGE_PER_IP, now
        )
        pw_bucket = _bucket("mfa-pw", str(principal.user_id))
        if await self._claim_login_attempt(pw_bucket, now) is None:
            locked_until = await self._locked_until(pw_bucket)
            await self.session.commit()
            raise TooManyAttempts(_seconds_until(locked_until or now, now))
        user = await self.session.get(User, principal.user_id)
        mfa = await self.session.get(UserMfa, principal.user_id)
        if user is None or not user.is_active:
            await self.session.commit()
            raise Unauthenticated()
        if mfa is None or mfa.enabled_at is None:
            await self.session.commit()
            raise MfaNotEnabled()
        stored = user.password_hash
        await self.session.commit()  # tanpa transaksi terbuka selama Argon2 (ADR 0006 §2)

        ok = False
        try:
            with hashing_slot():
                if stored is not None and len(password) <= _MAX_PASSWORD_CHARS:
                    ok = await run_in_hasher(verify_password, stored, password)
                else:
                    await run_in_hasher(dummy_verify, password)
        except HasherBusy:
            raise TooManyAttempts(1) from None

        user = await self._lock_user(principal.user_id)
        await self._recheck_caller_session(principal, meta, _now())
        mfa = await self._lock_mfa(user.id)
        method = None
        fail_bucket = _bucket("mfa-fail", str(user.id))
        if ok and user.password_hash == stored and mfa is not None and mfa.enabled_at is not None:
            # Hanya tebakan TOTP/pemulihan yang menghitung ke `mfa-fail`; kegagalan password
            # sudah dihitung di `mfa-pw`.
            if await self._claim_login_attempt(fail_bucket, now) is None:
                locked_until = await self._locked_until(fail_bucket)
                await self.session.commit()
                raise TooManyAttempts(_seconds_until(locked_until or now, now))
            method = await self._check_second_factor(user.id, mfa, code, recovery_code, now)
        if method is None or mfa is None:
            self._log("mfa.reauth_failed", meta, user_id=user.id, session_id=principal.session_id)
            await self.session.commit()
            raise MfaReauthFailed()
        await self._clear_failures(pw_bucket)
        await self._clear_failures(fail_bucket)
        if method == "recovery":
            self._log(
                "mfa.recovery_code_used", meta, user_id=user.id, session_id=principal.session_id
            )
        return user, mfa
