"""Error autentikasi (Problem Details; pesan id/en di `app.framework.errors._MESSAGES`)."""

from app.framework.errors import ProblemError


class AuthError(ProblemError):
    pass


class InvalidCredentials(AuthError):
    """Email tak terdaftar, password salah, atau akun nonaktif — sengaja identik."""

    code = "auth.invalid_credentials"
    status_code = 401


class Unauthenticated(AuthError):
    """Access/refresh token hilang, tidak valid, kedaluwarsa, atau sesinya dicabut."""

    code = "auth.unauthenticated"
    status_code = 401


class TooManyAttempts(AuthError):
    code = "auth.too_many_attempts"
    status_code = 429

    def __init__(self, retry_after: int) -> None:
        super().__init__(self.code)
        self.retry_after = retry_after


class InvalidResetToken(AuthError):
    code = "auth.invalid_reset_token"
    status_code = 400


class PasswordPolicyViolation(AuthError):
    code = "auth.password_policy"
    status_code = 422


class PhotoTooLarge(AuthError):
    code = "auth.photo_too_large"
    status_code = 413


class PhotoInvalid(AuthError):
    """Bukan JPEG utuh, sisi melebihi batas, atau kiriman terputus."""

    code = "auth.photo_invalid"
    status_code = 422


class PhotoNotFound(AuthError):
    code = "auth.photo_not_found"
    status_code = 404


class CsrfHeaderMissing(AuthError):
    code = "auth.csrf_header_missing"
    status_code = 403


class MfaSetupRequired(AuthError):
    """MFA wajib bagi user ini tetapi belum didaftarkan: hanya endpoint pendaftaran MFA terbuka."""

    code = "auth.mfa_setup_required"
    status_code = 403


class InvalidMfaChallenge(AuthError):
    """`mfa_token` tidak dikenal, kedaluwarsa, sudah dipakai, atau habis jatah percobaan."""

    code = "auth.mfa_invalid_challenge"
    status_code = 401


class InvalidMfaCode(AuthError):
    """Kode TOTP / kode pemulihan salah, sudah dipakai, atau kedaluwarsa (sengaja tak dibedakan)."""

    code = "auth.mfa_invalid_code"
    status_code = 401


class MfaCodeRejected(InvalidMfaCode):
    """Seperti `InvalidMfaCode` untuk user yang sudah login (bukan 401: tanpa refresh)."""

    status_code = 400


class MfaReauthFailed(AuthError):
    """Password dan/atau kode MFA salah saat re-autentikasi (sengaja tak dibedakan)."""

    code = "auth.mfa_reauth_failed"
    status_code = 403


class MfaAlreadyEnabled(AuthError):
    code = "auth.mfa_already_enabled"
    status_code = 409


class MfaNotEnabled(AuthError):
    code = "auth.mfa_not_enabled"
    status_code = 409


class MfaSetupNotStarted(AuthError):
    code = "auth.mfa_setup_not_started"
    status_code = 409


class MfaRequiredByPolicy(AuthError):
    """MFA diwajibkan kebijakan: tidak boleh dinonaktifkan oleh user."""

    code = "auth.mfa_required_by_policy"
    status_code = 403
