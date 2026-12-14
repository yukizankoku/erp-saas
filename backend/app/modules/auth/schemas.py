"""Schema API autentikasi. Password memakai `SecretStr` (repr disamarkan) tanpa batasan Pydantic:
batas panjang dicek di service agar error 422 Pydantic tidak pernah memantulkan isi password."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

ClientKind = Literal["web", "mobile"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(_Strict):
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr
    # web: refresh token di cookie HttpOnly; mobile: di body (disimpan di secure storage).
    client: ClientKind = "web"
    # Tenant yang dipilih saat login (ADR 0008 §4); keanggotaan aktif dicek, gagal → 403.
    tenant_id: UUID | None = None


class SwitchTenantRequest(_Strict):
    tenant_id: UUID


class AccessTokenResponse(BaseModel):
    """Access token baru ber-`tid`; refresh token tidak berubah."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - skema OAuth, bukan rahasia
    expires_in: int


class TenantOut(BaseModel):
    tenant_id: UUID
    name: str


class RefreshRequest(_Strict):
    # Hanya klien mobile; web memakai cookie + header `X-CSRF-Protection`.
    refresh_token: SecretStr | None = None


class PasswordResetRequest(_Strict):
    email: str = Field(min_length=3, max_length=254)


class PasswordResetConfirm(_Strict):
    token: SecretStr
    new_password: SecretStr


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    full_name: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - skema OAuth, bukan rahasia
    expires_in: int
    # Hanya terisi untuk klien mobile.
    refresh_token: str | None = None
    user: UserOut


class SessionOut(BaseModel):
    id: UUID
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    user_agent: str
    ip_address: str | None
    current: bool


class MfaChallengeResponse(BaseModel):
    """Login dengan MFA aktif: tanpa token; `mfa_token` dipakai di `POST /auth/mfa/verify`."""

    mfa_required: Literal[True] = True
    mfa_token: str
    expires_in: int


class _CodeChoice(_Strict):
    """Tepat satu dari `code` (TOTP) atau `recovery_code`. Nilai tak pernah dipantulkan."""

    code: SecretStr | None = None
    recovery_code: SecretStr | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "_CodeChoice":
        if (self.code is None) == (self.recovery_code is None):
            raise ValueError("provide exactly one of code or recovery_code")
        return self


class MfaVerifyRequest(_CodeChoice):
    mfa_token: SecretStr


class MfaSetupRequest(_Strict):
    password: SecretStr


class MfaActivateRequest(_Strict):
    password: SecretStr
    code: SecretStr


class MfaReauthRequest(_CodeChoice):
    password: SecretStr


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MfaActivateResponse(BaseModel):
    recovery_codes: list[str]
    # Token baru untuk sesi saat ini (amr mencakup "otp", tanpa klaim mfa_setup).
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - skema OAuth, bukan rahasia
    expires_in: int


class MfaRecoveryCodesResponse(BaseModel):
    recovery_codes: list[str]


class MfaStatusResponse(BaseModel):
    enabled: bool
    required: bool
    setup_pending: bool
    enabled_at: datetime | None
    recovery_codes_remaining: int
