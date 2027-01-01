"""Meta-test mode baca-saja paket (ADR 0020 §6): pengecualian hanya lewat daftar putih bernalasan.

Rute bertenant (`require_permission`/`require_member`) fail-closed saat paket tidak bisa ditulis;
endpoint bertanda `allow_when_read_only`/`allow_when_archived` harus tercantum di bawah. Tambah
entri hanya dengan alasan tertulis (dan review security bila rute menulis data bisnis).
"""

from fastapi.routing import APIRoute

from app.core.iam.markers import (
    ACCESS_ATTR,
    ALLOW_ARCHIVED,
    ALLOW_READ_ONLY,
    MEMBER,
    PERMISSION,
    PLAN_MODE_ATTR,
)
from app.core.plans.catalog import STATUSES
from app.core.plans.service import ARCHIVED_STATUSES, READ_ONLY, WRITABLE_STATUSES
from app.framework.resource_registry import resources
from app.main import create_app
from app.modules.generated import GENERATED_MODULES
from tests.test_route_access_meta import _walk, api_routes, route_markers

READ_ONLY_EXCEPTIONS: dict[tuple[str, str], str] = {
    ("POST", "/api/v1/notifications/read-all"): "status baca notifikasi milik sendiri",
    (
        "POST",
        "/api/v1/notifications/{notification_id}/read",
    ): "status baca notifikasi milik sendiri",
    ("PUT", "/api/v1/notifications/preferences"): "preferensi pribadi pengguna",
    ("PUT", "/api/v1/notifications/quiet-hours"): "preferensi pribadi pengguna",
    (
        "POST",
        "/api/v1/iam/members/{membership_id}/suspend",
    ): "hanya mencabut akses (keputusan PO 27 Des 2026, #259)",
    ("DELETE", "/api/v1/iam/invitations/{invitation_id}"): "hanya mencabut akses (seperti #259)",
}
ARCHIVED_EXCEPTIONS: dict[tuple[str, str], str] = {
    ("GET", "/api/v1/tenant/plan"): "halaman paket & tawaran upgrade",
    ("GET", "/api/v1/meta/exports"): "daftar ekspor milik pemanggil untuk unduh data (#274)",
    ("GET", "/api/v1/org/companies/export"): "tenant arsip tetap bisa mengambil datanya",
    ("GET", "/api/v1/org/branches/export"): "tenant arsip tetap bisa mengambil datanya",
    ("GET", "/api/v1/org/warehouses/export"): "tenant arsip tetap bisa mengambil datanya",
}
# Rute tanpa konteks tenant bermetode tak aman (tidak melewati mode baca-saja). Rute baru di sini
# wajib tidak menulis data tenant; tambahkan dengan alasan.
NON_TENANT_WRITES: dict[tuple[str, str], str] = {
    ("PUT", "/_local-storage/{key:path}"): "storage lokal dev/test (URL presigned)",
    ("POST", "/api/internal/email-outbox/dispatch"): "job sistem (secret internal)",
    ("POST", "/api/v1/auth/login"): "autentikasi",
    ("POST", "/api/v1/auth/logout"): "autentikasi",
    ("PATCH", "/api/v1/auth/me"): "profil user global sendiri (Keputusan PO 5)",
    ("PUT", "/api/v1/auth/me/photo"): "foto profil akun global sendiri (#65)",
    ("DELETE", "/api/v1/auth/me/photo"): "foto profil akun global sendiri (#65)",
    ("POST", "/api/v1/auth/mfa/recovery-codes/regenerate"): "MFA user sendiri",
    ("POST", "/api/v1/auth/mfa/totp/activate"): "MFA user sendiri",
    ("POST", "/api/v1/auth/mfa/totp/disable"): "MFA user sendiri",
    ("POST", "/api/v1/auth/mfa/totp/setup"): "MFA user sendiri",
    ("POST", "/api/v1/auth/mfa/verify"): "autentikasi",
    ("POST", "/api/v1/auth/password-reset/confirm"): "autentikasi",
    ("POST", "/api/v1/auth/password-reset/request"): "autentikasi",
    ("POST", "/api/v1/auth/refresh"): "autentikasi",
    ("POST", "/api/v1/auth/sessions/revoke-others"): "sesi user sendiri",
    ("DELETE", "/api/v1/auth/sessions/{session_id}"): "sesi user sendiri",
    ("POST", "/api/v1/auth/switch-tenant"): "memilih tenant (hanya audit masuk)",
    # Menulis membership tenant dari token undangan: mode paket dicek sendiri di `_claim`
    # (test_iam_invitations.test_read_only_plan_blocks_acceptance).
    ("POST", "/api/v1/iam/invitations/accept"): "mode paket dicek di service (#65)",
    ("POST", "/api/v1/iam/invitations/register"): "mode paket dicek di service (#65)",
    ("POST", "/api/v1/iam/invitations/lookup"): "hanya membaca undangan milik token",
    # Belum ada tenant: hasilnya tenant baru dengan Trial (ADR 0022).
    ("POST", "/api/v1/iam/signup"): "pendaftaran mandiri: hanya meminta email",
    ("POST", "/api/v1/iam/signup/lookup"): "pendaftaran mandiri: hanya membaca milik token",
    ("POST", "/api/v1/iam/signup/complete"): "pendaftaran mandiri: membuat tenant baru",
}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def test_plan_statuses_are_all_classified() -> None:
    """Status baru di katalog wajib diputuskan sadar (bisa tulis / baca-saja / arsip)."""
    assert set(STATUSES) == WRITABLE_STATUSES | {READ_ONLY} | ARCHIVED_STATUSES
    assert not WRITABLE_STATUSES & ARCHIVED_STATUSES


def test_tenant_dependencies_enforce_the_plan_mode() -> None:
    """Dependency bertanda `permission`/`member` wajib memanggil `_enforce_plan_mode`."""
    for rc in api_routes(create_app()):
        for dep in _walk(rc.dependant):
            if getattr(dep.call, ACCESS_ATTR, None) in {PERMISSION, MEMBER}:
                names = dep.call.__code__.co_names  # type: ignore[union-attr]
                assert "_enforce_plan_mode" in names, rc.path


def test_non_tenant_writes_match_the_whitelist() -> None:
    found = set()
    for rc in api_routes(create_app()):
        route = rc.original_route
        assert isinstance(route, APIRoute)
        kinds = {kind for kind, _ in route_markers(rc)}
        if kinds & {PERMISSION, MEMBER}:
            # Metode aman lolos mode baca-saja: rute bertenant tak boleh mendeklarasikannya sendiri.
            extra = route.methods & {"HEAD", "OPTIONS"}
            assert extra <= ({"HEAD"} if "GET" in route.methods else set()), rc.path
            continue
        found |= {(m, rc.path or "") for m in route.methods & UNSAFE}
    assert found == set(NON_TENANT_WRITES)


def _marked() -> dict[tuple[str, str], tuple[str, set[str]]]:
    found: dict[tuple[str, str], tuple[str, set[str]]] = {}
    for rc in api_routes(create_app()):
        route = rc.original_route
        assert isinstance(route, APIRoute)
        mode = getattr(route.endpoint, PLAN_MODE_ATTR, None)
        if mode is None:
            continue
        kinds = {kind for kind, _ in route_markers(rc)}
        for method in route.methods - {"HEAD"}:
            found[(method, rc.path or "")] = (mode, kinds)
    return found


def test_plan_mode_exceptions_match_the_whitelist() -> None:
    marked = _marked()
    assert {k for k, (mode, _) in marked.items() if mode == ALLOW_READ_ONLY} == set(
        READ_ONLY_EXCEPTIONS
    )
    assert {k for k, (mode, _) in marked.items() if mode == ALLOW_ARCHIVED} == set(
        ARCHIVED_EXCEPTIONS
    ) | {
        # Ekspor daftar modul hasil generate: tenant arsip tetap bisa mengambil datanya.
        ("GET", f"/api/v1{resources.require(key).ui.endpoints.base}/export")
        for key in resources
        if key.split(".")[0] in GENERATED_MODULES
    }


def test_plan_mode_markers_sit_on_tenant_routes_only() -> None:
    for key, (_, kinds) in _marked().items():
        assert kinds & {PERMISSION, MEMBER}, f"{key}: penanda paket tanpa konteks tenant"


def test_read_only_exceptions_are_unsafe_methods() -> None:
    """GET sudah boleh saat `read_only`; penanda di GET hanya membingungkan daftar putih."""
    for method, path in READ_ONLY_EXCEPTIONS:
        assert method in UNSAFE, path


def test_every_listed_export_source_has_an_archived_export_route() -> None:
    """`GET /meta/exports` menunjuk `{base}/export` untuk tiap sumber daya terdaftar (#274)."""
    marked = _marked()
    for key in resources:
        path = f"/api/v1{resources.require(key).ui.endpoints.base}/export"
        assert marked.get(("GET", path), ("", set()))[0] == ALLOW_ARCHIVED, key
