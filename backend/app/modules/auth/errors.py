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


class CsrfHeaderMissing(AuthError):
    code = "auth.csrf_header_missing"
    status_code = 403
