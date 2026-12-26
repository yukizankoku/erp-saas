"""Meta-test mode baca-saja paket (ADR 0020 §6): pengecualian hanya lewat daftar putih bernalasan.

Rute bertenant (`require_permission`/`require_member`) fail-closed saat paket tidak bisa ditulis;
endpoint bertanda `allow_when_read_only`/`allow_when_archived` harus tercantum di bawah. Tambah
entri hanya dengan alasan tertulis (dan review security bila rute menulis data bisnis).
"""

from fastapi.routing import APIRoute

from app.core.iam.markers import ALLOW_ARCHIVED, ALLOW_READ_ONLY, MEMBER, PERMISSION, PLAN_MODE_ATTR
from app.main import create_app
from tests.test_route_access_meta import api_routes, route_markers

READ_ONLY_EXCEPTIONS: dict[tuple[str, str], str] = {
    ("POST", "/api/v1/notifications/read-all"): "status baca notifikasi milik sendiri",
    (
        "POST",
        "/api/v1/notifications/{notification_id}/read",
    ): "status baca notifikasi milik sendiri",
    ("PUT", "/api/v1/notifications/preferences"): "preferensi pribadi pengguna",
    ("PUT", "/api/v1/notifications/quiet-hours"): "preferensi pribadi pengguna",
}
ARCHIVED_EXCEPTIONS: dict[tuple[str, str], str] = {
    ("GET", "/api/v1/tenant/plan"): "halaman paket & tawaran upgrade",
}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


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
    )


def test_plan_mode_markers_sit_on_tenant_routes_only() -> None:
    for key, (_, kinds) in _marked().items():
        assert kinds & {PERMISSION, MEMBER}, f"{key}: penanda paket tanpa konteks tenant"


def test_read_only_exceptions_are_unsafe_methods() -> None:
    """GET sudah boleh saat `read_only`; penanda di GET hanya membingungkan daftar putih."""
    for method, path in READ_ONLY_EXCEPTIONS:
        assert method in UNSAFE, path
