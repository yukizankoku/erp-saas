"""Schema API autentikasi. Password memakai `SecretStr` (repr disamarkan) tanpa batasan Pydantic:
batas panjang dicek di service agar error 422 Pydantic tidak pernah memantulkan isi password."""

import unicodedata
from datetime import datetime
from typing import Literal
from uuid import UUID
from zoneinfo import available_timezones

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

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
    locale: str | None = None
    timezone: str | None = None
    # None = belum ada foto; nilainya berganti tiap foto diganti.
    photo_updated_at: datetime | None = None


# Himpunan zona IANA dihitung sekali (available_timezones() memindai berkas tz tiap panggilan).
# `localtime`/`posixrules`/`Factory` ada di data tz tetapi bukan zona sungguhan.
_NOT_REAL_ZONES = frozenset({"localtime", "posixrules", "Factory"})
_VALID_TIMEZONES: frozenset[str] = frozenset(available_timezones()) - _NOT_REAL_ZONES
_FORBIDDEN_NAME_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def clean_full_name(value: object) -> str:
    """Nama orang satu baris: NFC, tanpa spasi tepi dan karakter kontrol/format."""
    if not isinstance(value, str):
        raise ValueError("must be a string")
    value = unicodedata.normalize("NFC", value).strip()
    if any(unicodedata.category(ch) in _FORBIDDEN_NAME_CATEGORIES for ch in value):
        raise ValueError("control or formatting characters are not allowed")
    return value


class UserProfileUpdate(_Strict):
    """PATCH /auth/me: field yang tidak dikirim tidak diubah; `locale`/`timezone` null = reset."""

    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    locale: Literal["id", "en"] | None = None
    timezone: str | None = Field(default=None, max_length=64)

    @field_validator("full_name", mode="before")
    @classmethod
    def _clean_name(cls, value: object) -> object:
        return value if value is None else clean_full_name(value)

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str | None) -> str | None:
        if value is not None and value not in _VALID_TIMEZONES:
            raise ValueError("unknown IANA time zone")
        return value

    @model_validator(mode="after")
    def _no_null_name(self) -> "UserProfileUpdate":
        if "full_name" in self.model_fields_set and self.full_name is None:
            raise ValueError("full_name cannot be null")
        return self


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


class RevokedSessionsResponse(BaseModel):
    revoked: int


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
