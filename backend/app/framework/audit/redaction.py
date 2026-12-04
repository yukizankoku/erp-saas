"""Penyaring nilai audit: denylist pusat + serialisasi JSON aman (ADR 0010 §3).

Field sensitif tidak pernah ditulis nilainya: diganti `REDACTED` (perubahan tetap tercatat, isinya
tidak). Aturan nama berlaku ke kolom model maupun kunci bersarang di JSON (`custom_fields`).
Model dapat menambah lewat `__audit_redact__` (diredaksi) atau `__audit_exclude__` (dihilangkan);
nilai `bytes` (kolom terenkripsi `field_crypto`, hash biner) selalu diredaksi apa pun namanya.

`redact_error` milik antrean job (`pg_jobs`) khusus teks error (mencabut token/alamat dari pesan
bebas) — bukan untuk nilai field terstruktur, jadi tidak dipakai di sini.
"""

import re
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

REDACTED = "[redacted]"
MAX_STRING = 2000
MAX_DEPTH = 6

# Nama segmen (dipisah `_`) atau akhiran/substring yang menandai nilai rahasia.
_SENSITIVE_NAME = re.compile(
    r"(password|passwd|passphrase|secret|token|totp|otp_|_otp|^otp$|recovery|api_?key|private_?key"
    r"|credential|cvv|ciphertext)"
    r"|(_hash$|^hash$|_enc$|_encrypted$|^encrypted_|_salt$|^pin$|_pin$|^pwd$|_pwd$)",
    re.IGNORECASE,
)


def is_sensitive_name(name: str) -> bool:
    return _SENSITIVE_NAME.search(name) is not None


def to_jsonable(value: Any, *, depth: int = 0) -> Any:
    """Nilai → struktur JSON (UUID/Decimal/tanggal/enum aman); kunci sensitif diredaksi."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return str(value)  # NaN/inf bukan JSON valid; uang tidak pernah float (PRD §6.7)
    if isinstance(value, bytes | bytearray | memoryview):
        return REDACTED
    if isinstance(value, Enum):
        return to_jsonable(value.value, depth=depth)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, str):
        return value if len(value) <= MAX_STRING else value[:MAX_STRING] + "…[truncated]"
    if depth >= MAX_DEPTH:
        return "[truncated]"
    if isinstance(value, Mapping):
        return {
            str(k): REDACTED if is_sensitive_name(str(k)) else to_jsonable(v, depth=depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [to_jsonable(v, depth=depth + 1) for v in value]
    if isinstance(value, set | frozenset):
        return sorted((to_jsonable(v, depth=depth + 1) for v in value), key=str)
    return to_jsonable(str(value), depth=depth + 1)


def audit_value(name: str, value: Any, *, redact: frozenset[str] = frozenset()) -> Any:
    """Nilai field `name` untuk audit: diredaksi bila nama sensitif / diminta model."""
    if value is None:
        return None
    if name in redact or is_sensitive_name(name):
        return REDACTED
    return to_jsonable(value)
