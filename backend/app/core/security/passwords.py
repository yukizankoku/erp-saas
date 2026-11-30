"""Hash password Argon2id & kebijakan password (CORE-IAM-02, PRD §10.2, ADR 0006 §2).

Parameter = profil default argon2-cffi (RFC 9106 "low memory": t=3, m=64 MiB, p=4). Hash lama
dengan parameter lebih lemah di-rehash otomatis saat login berhasil (`needs_rehash`).
Kebijakan berbasis panjang (ASVS 2.1.1/2.1.2): 12 s.d. 128 karakter, tanpa aturan komposisi & tanpa
rotasi paksa. Password tidak pernah dicatat, dikembalikan API, atau disertakan di pesan error.
"""

import contextlib

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128

_hasher = PasswordHasher()  # type=Argon2id (default)

# Hash tiruan untuk menyamakan waktu respons saat email tidak terdaftar (anti user enumeration).
_DUMMY_HASH = _hasher.hash("dummy-password-for-timing-equalisation")


class PasswordPolicyError(ValueError):
    """Password tidak memenuhi kebijakan panjang."""


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")


def hash_password(password: str) -> str:
    check_password_policy(password)
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """True bila cocok. Akun tanpa password (`None`) tetap menghabiskan waktu verifikasi."""
    if password_hash is None:
        _burn(password)
        return False
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except (InvalidHashError, VerificationError):
        return False


def dummy_verify(password: str) -> None:
    """Jalankan satu verifikasi Argon2id yang pasti gagal (jalur email tidak dikenal)."""
    _burn(password)


def needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def _burn(password: str) -> None:
    with contextlib.suppress(VerificationError):
        _hasher.verify(_DUMMY_HASH, password)
