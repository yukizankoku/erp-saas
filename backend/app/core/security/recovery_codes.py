"""Kode pemulihan MFA (ADR 0007): 100 bit acak, ditampilkan sekali, disimpan sebagai hash SHA-256.

Entropi tinggi (>= 80 bit) membuat hash cepat memadai (brute force tak layak, tanpa kebutuhan
stretching); hash diberi namespace + `user_id` sehingga kode yang sama pada user lain berbeda hash
dan tabel pelangi tak berlaku.
"""

import base64
import hashlib
import secrets
from uuid import UUID

CODE_COUNT = 10
_GROUPS = 4
_GROUP_LEN = 5  # 4 x 5 karakter base32 = 100 bit


def generate_code() -> str:
    raw = base64.b32encode(secrets.token_bytes(13)).decode("ascii")  # 104 bit -> >= 20 karakter
    chars = raw[: _GROUPS * _GROUP_LEN]
    return "-".join(chars[i : i + _GROUP_LEN] for i in range(0, len(chars), _GROUP_LEN))


def generate_codes(count: int = CODE_COUNT) -> list[str]:
    return [generate_code() for _ in range(count)]


def normalize(code: str) -> str:
    return code.replace("-", "").replace(" ", "").strip().upper()


def hash_code(user_id: UUID, code: str) -> bytes:
    return hashlib.sha256(f"mfa-recovery\x00{user_id}\x00{normalize(code)}".encode()).digest()
