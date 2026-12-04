"""Access token (JWT HS256) & token acak sekali pakai (ADR 0006 §3).

- Access token: JWT HS256 berumur ≤ 15 menit, klaim `sub` (user), `sid` (sesi), `typ=access`,
  `aud`, `iat`, `exp`. Verifikasi memaksa algoritme HS256 (tolak `none`/RS*), audiens, dan
  keberadaan semua klaim. Sesi tetap dicek ke database di setiap request (pencabutan langsung).
- Token buram (refresh, reset password): 256 bit acak `secrets.token_urlsafe(32)`; database hanya
  menyimpan SHA-256-nya (token berentropi tinggi → hash cepat cukup, tak perlu Argon2).
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt

ALGORITHM = "HS256"
AUDIENCE = "erp-api"
ACCESS_TOKEN_TYPE = "access"  # noqa: S105 - nilai klaim `typ`, bukan rahasia
_MIN_SECRET_LENGTH = 32


class InvalidAccessToken(Exception):
    """Token tidak valid, kedaluwarsa, atau bukan access token (sengaja tanpa rincian)."""


@dataclass(frozen=True, slots=True)
class AccessClaims:
    user_id: UUID
    session_id: UUID
    expires_at: datetime
    # Metode autentikasi (RFC 8176): ["pwd"] atau ["pwd", "otp"]; token lama tanpa klaim = ["pwd"].
    amr: tuple[str, ...] = ("pwd",)
    # True = MFA wajib tetapi belum didaftarkan: hanya endpoint pendaftaran MFA yang boleh dipakai.
    mfa_setup: bool = False


class AccessTokenCodec:
    def __init__(self, secret: str | None, ttl_seconds: int) -> None:
        if secret is not None and len(secret) < _MIN_SECRET_LENGTH:
            raise ValueError(f"auth token secret must be at least {_MIN_SECRET_LENGTH} characters")
        # Kosong (lokal/test) = acak per proses; staging/production dijaga `unsafe_reasons`.
        self._key = secret or secrets.token_urlsafe(48)
        self.ttl_seconds = ttl_seconds

    def issue(
        self,
        user_id: UUID,
        session_id: UUID,
        *,
        now: datetime | None = None,
        amr: tuple[str, ...] = ("pwd",),
        mfa_setup: bool = False,
    ) -> str:
        issued = now or datetime.now(UTC)
        payload: dict[str, object] = {
            "sub": str(user_id),
            "sid": str(session_id),
            "typ": ACCESS_TOKEN_TYPE,
            "aud": AUDIENCE,
            "iat": int(issued.timestamp()),
            "exp": int((issued + timedelta(seconds=self.ttl_seconds)).timestamp()),
            "amr": list(amr),
        }
        if mfa_setup:
            payload["mfa_setup"] = True
        return jwt.encode(payload, self._key, algorithm=ALGORITHM)

    def decode(self, token: str) -> AccessClaims:
        try:
            payload = jwt.decode(
                token,
                self._key,
                algorithms=[ALGORITHM],
                audience=AUDIENCE,
                options={"require": ["sub", "sid", "typ", "aud", "iat", "exp"]},
            )
            if payload["typ"] != ACCESS_TOKEN_TYPE:
                raise InvalidAccessToken()
            amr = payload.get("amr", ["pwd"])
            if not isinstance(amr, list) or not all(isinstance(a, str) for a in amr):
                raise InvalidAccessToken()
            return AccessClaims(
                user_id=UUID(payload["sub"]),
                session_id=UUID(payload["sid"]),
                expires_at=datetime.fromtimestamp(payload["exp"], UTC),
                amr=tuple(amr),
                mfa_setup=payload.get("mfa_setup") is True,
            )
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise InvalidAccessToken() from exc


def new_opaque_token() -> str:
    """Token acak 256 bit, aman untuk URL & cookie."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> bytes:
    """SHA-256 dari token buram (32 byte) untuk disimpan & dicari di database."""
    return hashlib.sha256(token.encode("utf-8")).digest()
