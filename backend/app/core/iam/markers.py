"""Penanda deklarasi akses rute (ADR 0008 §5, §7). Murni Python (tanpa impor modul bisnis).

Setiap rute `APIRoute` wajib punya **tepat satu** dependency bertanda atribut `__access__`:
`permission` (`require_permission`), `public`, `authenticated` atau `internal_secret`. Dijaga
`tests/test_route_access_meta.py`; rute baru tanpa deklarasi = CI merah.
"""

from collections.abc import Callable
from typing import Any

ACCESS_ATTR = "__access__"
PERMISSION_ATTR = "__permission__"
PUBLIC = "public"
AUTHENTICATED = "authenticated"
INTERNAL_SECRET = "internal_secret"  # noqa: S105 - nama jenis penanda, bukan rahasia
PERMISSION = "permission"
MEMBER = "member"  # keanggotaan tenant aktif tanpa kode permission (`require_member`)


# Pengecualian mode baca-saja paket (ADR 0020 §6) pada fungsi endpoint; dijaga
# `tests/test_plan_mode_meta.py` (daftar putih bernalasan).
PLAN_MODE_ATTR = "__plan_mode__"
ALLOW_READ_ONLY = "read_only"  # metode tak aman tetap boleh saat `read_only`
ALLOW_ARCHIVED = "archived"  # boleh juga saat `archived`/`purge_pending` (semua metode)


def allow_when_read_only[F: Callable[..., Any]](func: F) -> F:
    """Endpoint tulis yang tetap boleh saat paket baca-saja (mis. preferensi pribadi)."""
    setattr(func, PLAN_MODE_ATTR, ALLOW_READ_ONLY)
    return func


def allow_when_archived[F: Callable[..., Any]](func: F) -> F:
    """Endpoint yang tetap boleh saat tenant diarsipkan (halaman paket, export)."""
    setattr(func, PLAN_MODE_ATTR, ALLOW_ARCHIVED)
    return func


def mark[F: Callable[..., Any]](func: F, kind: str, permission: str | None = None) -> F:
    setattr(func, ACCESS_ATTR, kind)
    if permission is not None:
        setattr(func, PERMISSION_ATTR, permission)
    return func


def public_endpoint() -> None:
    """Rute tanpa autentikasi (health, login, refresh, reset password). Pasang via `Depends`."""


def authenticated_only() -> None:
    """Rute terautentikasi tanpa tenant (`/me`, `/sessions`, `/logout`); rute wajib memakai
    `CurrentPrincipal` (atau `SetupPrincipal` untuk pendaftaran MFA, ADR 0007) dan tidak boleh
    memakai repository tenant (dicek meta-test + review)."""


mark(public_endpoint, PUBLIC)
mark(authenticated_only, AUTHENTICATED)
