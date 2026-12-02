"""TOTP (RFC 6238) dengan stdlib: HMAC-SHA1, 6 digit, langkah 30 detik (ADR 0007).

Parameter ini adalah default yang didukung semua aplikasi authenticator. Verifikasi menerima jendela
±1 langkah (selisih jam) dan membandingkan dengan `hmac.compare_digest`. Proteksi replay: pemanggil
menyimpan langkah terakhir yang diterima dan menolak kode dengan langkah <= langkah tersebut.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

DIGITS = 6
PERIOD = 30
WINDOW = 1  # ± langkah yang diterima
SECRET_BYTES = 20  # 160 bit (RFC 4226 §4)


def generate_secret() -> str:
    """Secret acak 160 bit, base32 tanpa padding (format yang dibaca authenticator)."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")


def _decode(secret_b32: str) -> bytes:
    padded = secret_b32.upper() + "=" * (-len(secret_b32) % 8)
    return base64.b32decode(padded)


def time_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // PERIOD)


def hotp(key: bytes, counter: int, digits: int = DIGITS) -> str:
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def totp_at(secret_b32: str, step: int) -> str:
    return hotp(_decode(secret_b32), step)


def normalize_code(code: str) -> str | None:
    """Buang spasi/strip; hanya tepat 6 digit ASCII yang valid."""
    cleaned = code.replace(" ", "").replace("-", "")
    if len(cleaned) == DIGITS and cleaned.isascii() and cleaned.isdigit():
        return cleaned
    return None


def verify_totp(
    secret_b32: str, code: str, *, now: float | None = None, last_used_step: int | None = None
) -> int | None:
    """Langkah waktu yang cocok (dan belum pernah dipakai), atau None.

    Semua langkah di jendela selalu dihitung & dibandingkan (tanpa early exit) agar waktu respons
    tidak membocorkan posisi kecocokan. Langkah <= `last_used_step` ditolak (replay).
    """
    cleaned = normalize_code(code)
    if cleaned is None:
        return None
    key = _decode(secret_b32)
    current = time_step(now)
    matched: int | None = None
    for step in range(current - WINDOW, current + WINDOW + 1):
        ok = hmac.compare_digest(hotp(key, step), cleaned)
        if ok and (last_used_step is None or step > last_used_step):
            matched = step if matched is None else max(matched, step)
    return matched


def provisioning_uri(secret_b32: str, *, account: str, issuer: str) -> str:
    """URI `otpauth://` untuk QR (dirender frontend). Berisi secret: jangan dilog."""
    label = f"{quote(issuer, safe='')}:{quote(account, safe='')}"
    query = urlencode(
        {
            "secret": secret_b32,
            "issuer": issuer,
            "algorithm": "SHA1",
            "digits": DIGITS,
            "period": PERIOD,
        },
        quote_via=quote,
    )
    return f"otpauth://totp/{label}?{query}"
