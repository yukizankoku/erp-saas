"""Unit lampiran: deteksi tipe (magic bytes), sanitasi nama, registry akses, header unduh."""

import io
import zipfile
from urllib.parse import parse_qs, urlsplit

import pytest

from app.core.adapters.storage import MemoryStorage, UrlSigner
from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.framework.attachments.access import ParentAccessRegistry
from app.framework.attachments.errors import ParentForbidden
from app.framework.attachments.filetype import (
    ALLOWED_TYPES,
    content_disposition,
    detect_content_type,
    sanitize_filename,
)

TID = uuid7()


def _zip(*names: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name in names:
            z.writestr(name, "x")
    return buf.getvalue()


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"%PDF-1.7\n...", "application/pdf"),
        (b"\x89PNG\r\n\x1a\n" + b"0" * 8, "image/png"),
        (b"\xff\xd8\xff\xe0" + b"0" * 8, "image/jpeg"),
        (b"GIF89a" + b"0" * 8, "image/gif"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        (
            _zip("[Content_Types].xml", "word/document.xml"),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        (
            _zip("[Content_Types].xml", "xl/workbook.xml"),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        (b"Halo, ini teks biasa\nbaris dua", "text/plain"),
        (b"a,b,c\n1,2,3\n", "text/plain"),
    ],
)
def test_detects_allowed_types(data: bytes, expected: str) -> None:
    assert detect_content_type(data) == expected
    assert expected in ALLOWED_TYPES


@pytest.mark.parametrize(
    "data",
    [
        b"<!DOCTYPE html><html><script>alert(1)</script></html>",
        b"  \n<html><body>x</body></html>",
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>',
        b'<?xml version="1.0"?><svg/>',
        b"plain text then <script>alert(1)</script>",
        b"",
        b"\x00\x01\x02binary",
        b"MZ\x90\x00 executable",
        _zip("evil.exe"),  # zip biasa (bukan OOXML)
        b"PK\x03\x04 not really a zip",
        b"\xef\xbb\xbf<html>",  # BOM + HTML
    ],
)
def test_rejects_html_svg_and_unknown(data: bytes) -> None:
    assert detect_content_type(data) is None


@pytest.mark.parametrize(
    "tail",
    [b"<script>alert(1)</script>", b"<svg onload=alert(1)>", b"\x00\x01binary", b"\xff\xfe"],
)
def test_text_markup_or_binary_after_first_4k_is_rejected(tail: bytes) -> None:
    """Regresi: pemeriksaan teks mencakup seluruh isi, bukan hanya 4096 byte pertama."""
    assert detect_content_type(b"a" * 5000 + tail) is None


def test_spoofed_pdf_extension_is_judged_by_content() -> None:
    # Nama "laporan.pdf" tak berpengaruh: hanya isi yang dinilai.
    assert detect_content_type(b"<html><body>fake pdf</body></html>") is None
    assert detect_content_type(b"%PDF-1.4 real") == "application/pdf"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\x\\laporan.pdf", "laporan.pdf"),
        ("a\r\nb.txt", "ab.txt"),
        (".htaccess", "htaccess"),
        ("na:me*?.pdf", "na_me__.pdf"),
        ("\u202egpj.exe", "gpj.exe"),  # RTL override dibuang
        ("   ", "file"),
        ("", "file"),
        ("...", "file"),
    ],
)
def test_sanitize_filename(raw: str, expected: str) -> None:
    assert sanitize_filename(raw) == expected


def test_sanitize_filename_truncates_keeping_extension() -> None:
    out = sanitize_filename("a" * 400 + ".pdf")
    assert len(out) <= 255 and out.endswith(".pdf")


def test_content_disposition_always_attachment_and_encoded() -> None:
    value = content_disposition('Laporan "Q1" é.pdf')
    assert value.startswith("attachment; ")
    assert "filename*=UTF-8''" in value and "%C3%A9" in value
    assert '"Q1"' not in value  # tanda kutip tak lolos ke fallback ASCII
    assert "\n" not in value and "\r" not in value


async def test_registry_is_deny_by_default() -> None:
    registry = ParentAccessRegistry()
    with pytest.raises(ParentForbidden):
        await registry.check(None, "unknown.model", uuid7(), "read", None)  # type: ignore[arg-type]


def test_registry_rejects_duplicates_and_bad_names() -> None:
    registry = ParentAccessRegistry()

    class Ok:
        async def check(self, session: object, parent_id: object, action: str) -> None:
            return None

    registry.register("x.y", Ok())  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        registry.register("x.y", Ok())  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        registry.register("", Ok())  # type: ignore[arg-type]


async def test_signed_download_headers_are_signed_and_allowlisted() -> None:
    signer = UrlSigner("test-secret-not-real")
    storage = MemoryStorage(signer)
    key = f"t/{TID}/attachments/{uuid7()}"
    headers = {
        "Content-Disposition": 'attachment; filename="a.pdf"',
        "X-Content-Type-Options": "nosniff",
    }
    with tenant_context(TID):
        url = await storage.presigned_download_url(key, 30, response_headers=headers)
        q = {k: v[0] for k, v in parse_qs(urlsplit(url.url).query).items()}
        norm = {k.lower(): v for k, v in headers.items()}
        assert signer.verify_signed("GET", key, int(q["exp"]), q["sig"], response_headers=norm)
        # header respons dipalsukan/dihapus → tanda tangan tak cocok
        assert not signer.verify_signed("GET", key, int(q["exp"]), q["sig"])
        tampered = {**norm, "content-disposition": "inline"}
        assert not signer.verify_signed(
            "GET", key, int(q["exp"]), q["sig"], response_headers=tampered
        )
        with pytest.raises(ValueError):
            await storage.presigned_download_url(key, 30, response_headers={"Set-Cookie": "x=1"})
        with pytest.raises(ValueError):
            await storage.presigned_download_url(
                key, 30, response_headers={"Content-Disposition": "a\r\nSet-Cookie: x"}
            )


def test_plain_text_markup_regex_linear_time() -> None:
    import time

    data = b"a <" + b" " * (2 * 1024 * 1024) + b"x"
    start = time.monotonic()
    assert detect_content_type(data) == "text/plain"
    assert time.monotonic() - start < 2


def test_upload_url_ttl_is_far_below_gc_rejected_retention() -> None:
    from app.core.config import Settings
    from app.framework.attachments.gc import REJECTED_RETENTION

    field = Settings.model_fields["attachment_upload_url_ttl_seconds"]
    limit = next(m.le for m in field.metadata if hasattr(m, "le"))
    assert limit <= 24 * 3600 <= REJECTED_RETENTION.total_seconds()
    with pytest.raises(ValueError):
        Settings(_env_file=None, attachment_upload_url_ttl_seconds=24 * 3600 + 1)  # type: ignore[call-arg]
