"""Registry isolasi rute produksi (`app.main`): spesifikasi + pengecualian berjustifikasi.

Menambah endpoint = wajib menambah entri di sini (atau test di `tests/test_isolation_meta.py`
gagal). Pengecualian hanya untuk rute publik/terautentikasi-tanpa-tenant/internal; rute
`require_permission` tidak bisa dikecualikan — wajib `IsolationSpec` dengan `seed`.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.framework.audit.recorder import record_event
from tests.isolation.harness import Call, IsolationSpec, Mode, RouteKey, SeedEnv

A = "/api/v1/auth"
_AUTH_USER_SCOPED = (
    "terautentikasi tanpa tenant; data dibatasi `principal.user_id` (bukan data tenant); "
    "isolasi antar-user: test_auth.test_cannot_see_or_revoke_sessions_of_other_users"
)
_PUBLIC = "publik tanpa autentikasi dan tanpa data tenant"

EXEMPT: dict[RouteKey, str] = {
    ("POST", f"{A}/login"): f"{_PUBLIC} (login; menghasilkan token)",
    ("POST", f"{A}/refresh"): f"{_PUBLIC}; dibatasi kepemilikan refresh token",
    ("POST", f"{A}/password-reset/request"): f"{_PUBLIC}; respons identik (anti-enumerasi)",
    ("POST", f"{A}/password-reset/confirm"): f"{_PUBLIC}; dibatasi token reset sekali pakai",
    ("POST", f"{A}/mfa/verify"): f"{_PUBLIC}; dibatasi tantangan MFA hasil login (ADR 0007)",
    ("POST", f"{A}/logout"): _AUTH_USER_SCOPED,
    ("GET", f"{A}/me"): _AUTH_USER_SCOPED,
    ("GET", f"{A}/sessions"): _AUTH_USER_SCOPED,
    ("DELETE", f"{A}/sessions/{{session_id}}"): _AUTH_USER_SCOPED,
    ("GET", f"{A}/mfa/status"): _AUTH_USER_SCOPED,
    ("POST", f"{A}/mfa/totp/setup"): _AUTH_USER_SCOPED,
    ("POST", f"{A}/mfa/totp/activate"): _AUTH_USER_SCOPED,
    ("POST", f"{A}/mfa/totp/disable"): _AUTH_USER_SCOPED,
    ("POST", f"{A}/mfa/recovery-codes/regenerate"): _AUTH_USER_SCOPED,
    ("GET", f"{A}/tenants"): (
        "terautentikasi tanpa tenant; hanya keanggotaan aktif milik `principal.user_id` "
        "(policy RLS `self_membership_select`); isolasi: test_tenant_token."
        "test_list_tenants_returns_only_own_active_memberships"
    ),
    ("POST", f"{A}/switch-tenant"): (
        "terautentikasi; tenant tujuan dicek ulang ke keanggotaan aktif user (respons hanya "
        "token); isolasi: test_tenant_token."
        "test_switch_tenant_denies_deactivated_member_and_inactive_tenant"
    ),
    ("POST", "/api/internal/email-outbox/dispatch"): (
        "internal (rahasia bersama, bukan principal pengguna); lintas-tenant by design: "
        "worker outbox, tanpa input tenant dari klien"
    ),
    ("GET", "/api/v1/health"): f"{_PUBLIC}; tanpa akses data",
    ("GET", "/api/v1/health/db"): f"{_PUBLIC}; hanya `SELECT current_database()`",
}


def _fail_closed(method: str, url: str, json: object = None) -> IsolationSpec:
    async def seed(_: SeedEnv) -> Call:
        # Placeholder fail-closed menolak sebelum payload/ID diperiksa; UUID nol cukup.
        return Call(method, url, json=json)

    return IsolationSpec(seed=seed, mode=Mode.DENY_ALL)


_AUD = "/api/v1/audit"


async def _audit_row(env: SeedEnv) -> tuple[UUID, UUID]:
    """Event audit BARU di tenant A dengan entity_id unik → (entity_id, id baris)."""
    entity_id = uuid7()
    async with AsyncSession(env.admin) as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id):
            row_id = await record_event(
                session,
                "print",
                entity_type="isolation_probe",
                entity_id=entity_id,
                company_id=env.world.company_x,
            )
        await session.commit()
    return entity_id, row_id


async def _seed_audit_history(env: SeedEnv) -> Call:
    entity_id, row_id = await _audit_row(env)
    return Call(
        "GET", f"{_AUD}/records/isolation_probe/{entity_id}", ids=(str(entity_id), str(row_id))
    )


async def _seed_audit_events(env: SeedEnv) -> Call:
    entity_id, row_id = await _audit_row(env)
    return Call(
        "GET",
        f"{_AUD}/events",
        params={"entity_type": "isolation_probe", "entity_id": str(entity_id)},
        ids=(str(entity_id), str(row_id)),
    )


_ATT = "/api/v1/attachments"
_ZERO = "00000000-0000-0000-0000-000000000000"
SPECS: dict[RouteKey, IsolationSpec] = {
    # Audit (#9 B): read-only; tenant B hanya melihat auditnya sendiri (kosong untuk id A).
    ("GET", f"{_AUD}/records/{{entity_type}}/{{entity_id}}"): IsolationSpec(
        seed=_seed_audit_history, cross_tenant="empty"
    ),
    ("GET", f"{_AUD}/events"): IsolationSpec(seed=_seed_audit_events, cross_tenant="empty"),
    # Lampiran (#69): `get_tenant_scope` menolak semua sampai RBAC terintegrasi (tindak lanjut
    # #64). Ganti dengan IsolationSpec(mode TENANT) saat `require_permission` dipasang.
    ("POST", f"{_ATT}/uploads"): _fail_closed(
        "POST",
        f"{_ATT}/uploads",
        {"parent_model": "x", "parent_id": _ZERO, "filename": "a.txt", "size_bytes": 1},
    ),
    ("POST", f"{_ATT}/{{attachment_id}}/confirm"): _fail_closed("POST", f"{_ATT}/{_ZERO}/confirm"),
    ("GET", _ATT): _fail_closed("GET", f"{_ATT}?parent_model=x&parent_id={_ZERO}"),
    ("GET", f"{_ATT}/{{attachment_id}}/download-url"): _fail_closed(
        "GET", f"{_ATT}/{_ZERO}/download-url"
    ),
}
