"""Deteksi tipe berkas dari magic bytes + sanitasi nama berkas (CORE-ATT-02).

Ekstensi dan header klien tidak pernah dipercaya. Hanya tipe di `ALLOWED_TYPES` yang lolos; HTML,
SVG, XML, skrip, dan apa pun yang tak dikenali dikembalikan `None` (ditolak).
"""

import io
import re
import unicodedata
import zipfile

ALLOWED_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "text/plain",
    }
)

_OOXML = {
    "word/": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xl/": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt/": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
_MARKUP = re.compile(
    rb"<\s*(?:[!?/]\s*)?(html|head|body|script|svg|iframe|xml|doctype|object|embed)", re.I
)
_TEXT_CONTROL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _ooxml_type(data: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError, OSError):
        return None
    if "[Content_Types].xml" not in names:
        return None
    for prefix, content_type in _OOXML.items():
        if any(name.startswith(prefix) for name in names):
            return content_type
    return None


def _is_plain_text(data: bytes) -> bool:
    if not data:
        return False
    # Seluruh isi diperiksa (bukan hanya kepala): markup/biner setelah byte ke-4096 tak lolos.
    if _TEXT_CONTROL.search(data) is not None:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    stripped = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    # Teks yang diawali markup / memuat tag berbahaya = HTML/SVG/XML menyamar → tolak.
    return not stripped.startswith(b"<") and _MARKUP.search(data) is None


def detect_content_type(data: bytes) -> str | None:
    """Tipe MIME dari isi berkas bila termasuk allowlist; selain itu `None`."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"PK\x03\x04"):
        return _ooxml_type(data)
    return "text/plain" if _is_plain_text(data) else None


_FORBIDDEN_NAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
MAX_FILENAME_LENGTH = 255


def sanitize_filename(raw: str) -> str:
    """Nama berkas aman untuk disimpan/ditampilkan: tanpa path, kontrol/format char, titik awal."""
    name = unicodedata.normalize("NFC", raw).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    name = _FORBIDDEN_NAME_CHARS.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip().lstrip(".").strip()
    if len(name) > MAX_FILENAME_LENGTH:
        stem, dot, ext = name.rpartition(".")
        ext = ext[:16]
        name = (stem[: MAX_FILENAME_LENGTH - len(ext) - 1] + "." + ext) if dot else name[:255]
    return name or "file"


def content_disposition(filename: str) -> str:
    """`attachment` SELALU (tak pernah inline), RFC 6266: fallback ASCII + `filename*` UTF-8."""
    from urllib.parse import quote

    ascii_name = re.sub(r'[^\x20-\x7e]|["\\%]', "_", filename)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"
