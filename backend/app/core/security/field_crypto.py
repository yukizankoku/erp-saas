"""Enkripsi tingkat field AES-256-GCM dengan rotasi kunci (ADR 0007).

Format ciphertext: `0x01 | len(kid) (1 byte) | kid (ASCII) | nonce (12 byte) | ciphertext+tag`.
Versi + key id di awal memungkinkan rotasi: enkripsi memakai kunci aktif (pertama di daftar),
dekripsi memilih kunci berdasarkan `kid`. AAD mengikat nilai ke konteksnya (mis.
`user_mfa.totp_secret:<user_id>`) sehingga ciphertext tak bisa dipindah ke baris/kolom lain.

Kunci dari env `FIELD_ENCRYPTION_KEYS` = `kid1:base64key,kid0:base64key` (32 byte/kunci). Plaintext,
kunci, dan ciphertext tidak pernah dimasukkan ke pesan error/log.
"""

import base64
import binascii
import hashlib
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 1
KEY_BYTES = 32
_NONCE_BYTES = 12
_KID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

# Kunci dev/test yang SENGAJA tidak rahasia. Hanya dipakai di luar staging/production (provider).
DEV_KEY_ID = "dev-insecure"
DEV_KEY = hashlib.sha256(b"erp-saas INSECURE dev-only field encryption key").digest()


class FieldCryptoError(Exception):
    """Dekripsi/enkripsi gagal (kunci/AAD salah, data rusak). Tanpa rincian sensitif."""


class FieldCryptoUnavailable(FieldCryptoError):
    """Kunci tidak dikonfigurasi/tidak valid: gagal tertutup."""


def parse_keys(raw: str) -> list[tuple[str, bytes]]:
    """`kid:base64,...` -> [(kid, key)]. Pesan error tidak memuat nilai kunci."""
    keys: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        kid, sep, b64 = item.partition(":")
        if not sep or not _KID_RE.match(kid) or kid in seen:
            raise FieldCryptoUnavailable("FIELD_ENCRYPTION_KEYS: invalid or duplicate key id")
        try:
            key = base64.b64decode(b64 + "=" * (-len(b64) % 4), altchars=b"-_", validate=True)
        except (binascii.Error, ValueError):
            raise FieldCryptoUnavailable(
                f"FIELD_ENCRYPTION_KEYS: key {kid!r} is not base64"
            ) from None
        if len(key) != KEY_BYTES:
            raise FieldCryptoUnavailable(f"FIELD_ENCRYPTION_KEYS: key {kid!r} must be 32 bytes")
        seen.add(kid)
        keys.append((kid, key))
    if not keys:
        raise FieldCryptoUnavailable("FIELD_ENCRYPTION_KEYS: no keys configured")
    return keys


class FieldCipher:
    def __init__(self, keys: list[tuple[str, bytes]], *, unavailable: str | None = None) -> None:
        self._unavailable = unavailable
        self._keys = dict(keys)
        self._active = keys[0][0] if keys else None

    @classmethod
    def unavailable(cls, reason: str) -> "FieldCipher":
        return cls([], unavailable=reason)

    def _require(self) -> None:
        if self._active is None:
            raise FieldCryptoUnavailable(self._unavailable or "field encryption is not configured")

    def encrypt(self, plaintext: str | bytes, aad: str) -> bytes:
        self._require()
        assert self._active is not None
        data = plaintext.encode("utf-8") if isinstance(plaintext, str) else plaintext
        kid = self._active.encode("ascii")
        nonce = os.urandom(_NONCE_BYTES)
        body = AESGCM(self._keys[self._active]).encrypt(nonce, data, aad.encode("utf-8"))
        return bytes([VERSION, len(kid)]) + kid + nonce + body

    def decrypt(self, blob: bytes, aad: str) -> bytes:
        self._require()
        try:
            if blob[0] != VERSION:
                raise FieldCryptoError("unsupported ciphertext version")
            kid_len = blob[1]
            kid = blob[2 : 2 + kid_len].decode("ascii")
            nonce = blob[2 + kid_len : 2 + kid_len + _NONCE_BYTES]
            body = blob[2 + kid_len + _NONCE_BYTES :]
            key = self._keys[kid]
            return AESGCM(key).decrypt(nonce, body, aad.encode("utf-8"))
        except FieldCryptoError:
            raise
        except (InvalidTag, IndexError, KeyError, UnicodeDecodeError, ValueError):
            raise FieldCryptoError("field decryption failed") from None

    def decrypt_str(self, blob: bytes, aad: str) -> str:
        return self.decrypt(blob, aad).decode("utf-8")

    def needs_rotation(self, blob: bytes) -> bool:
        """True bila ciphertext memakai kunci non-aktif (tulis ulang lewat `encrypt`)."""
        return len(blob) > 2 and blob[2 : 2 + blob[1]].decode("ascii", "replace") != self._active
