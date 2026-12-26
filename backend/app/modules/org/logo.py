"""Logo company (CORE-ORG-01, ADR 0013 addendum): batas, kunci objek, dan verifikasi unggahan.

Kunci selalu dibuat server di `t/<tenant>/logos/<company_id>/<uuid7>.<ext>`. Sebelum dipasang,
objek diverifikasi: ada, maks. `LOGO_MAX_BYTES`, dan isinya (magic bytes) sesuai ekstensi kunci.
SVG tidak diizinkan.
"""

from uuid import UUID

from app.core.ids import uuid7
from app.core.ports.storage import ObjectStorage, tenant_key
from app.framework.attachments.filetype import detect_content_type
from app.framework.errors import ProblemError

LOGO_MAX_BYTES = 1024 * 1024
LOGO_UPLOAD_URL_TTL_SECONDS = 60
_HEADER_BYTES = 16  # cukup untuk magic bytes PNG/JPEG/WebP
LOGO_TYPES: dict[str, str] = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
_TYPE_BY_EXTENSION = {ext: content_type for content_type, ext in LOGO_TYPES.items()}
# Adapter yang tak menyimpan content type (filesystem dev) melaporkan biner opak.
_OPAQUE = "application/octet-stream"


class LogoError(ProblemError):
    code = "org.logo_error"
    status_code = 422


class LogoMissing(LogoError):
    code = "org.logo_missing"


class LogoTooLarge(LogoError):
    code = "org.logo_too_large"


class LogoTypeNotAllowed(LogoError):
    code = "org.logo_type_not_allowed"


def new_logo_key(company_id: UUID, content_type: str) -> str:
    return tenant_key("logos", str(company_id), f"{uuid7()}.{LOGO_TYPES[content_type]}")


def logo_content_type(key: str) -> str | None:
    """Tipe gambar menurut ekstensi kunci; `None` bila di luar allowlist."""
    return _TYPE_BY_EXTENSION.get(key.rpartition(".")[2])


async def verify_logo_object(storage: ObjectStorage, key: str) -> None:
    """`key` wajib sudah lolos cek prefiks tenant+company."""
    expected = logo_content_type(key)
    if expected is None:
        raise LogoTypeNotAllowed()
    stat = await storage.stat(key)  # ukuran ditolak SEBELUM isi diunduh
    if stat is None:
        raise LogoMissing()
    if stat.size > LOGO_MAX_BYTES:
        raise LogoTooLarge()
    if stat.content_type not in (expected, _OPAQUE):
        raise LogoTypeNotAllowed()
    try:
        header = await storage.get(key, max_bytes=_HEADER_BYTES)
    except FileNotFoundError:
        raise LogoMissing() from None
    if detect_content_type(header) != expected:
        raise LogoTypeNotAllowed()
