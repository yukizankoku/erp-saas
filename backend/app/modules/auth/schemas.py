"""Schema API autentikasi. Password memakai `SecretStr` (repr disamarkan) tanpa batasan Pydantic:
batas panjang dicek di service agar error 422 Pydantic tidak pernah memantulkan isi password."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

ClientKind = Literal["web", "mobile"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(_Strict):
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr
    # web: refresh token di cookie HttpOnly; mobile: di body (disimpan di secure storage).
    client: ClientKind = "web"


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
