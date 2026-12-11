"""Registry isolasi rute produksi (`app.main`): spesifikasi + pengecualian berjustifikasi.

Menambah endpoint = wajib menambah entri di sini (atau test di `tests/test_isolation_meta.py`
gagal). Pengecualian hanya untuk rute publik/terautentikasi-tanpa-tenant/internal; rute
`require_permission` tidak bisa dikecualikan — wajib `IsolationSpec` dengan `seed`.
"""

from collections.abc import Awaitable, Callable
from datetime import time
from uuid import UUID

import sqlalchemy as sa

from app.modules.notifications.models import (
    Notification,
    NotificationPreference,
    NotificationSettings,
)
from tests.integration.iam_helpers import new_user, tenant_session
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


_ATT = "/api/v1/attachments"
_ZERO = "00000000-0000-0000-0000-000000000000"
SPECS: dict[RouteKey, IsolationSpec] = {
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


# ------------------------------------------------------------------ notifikasi (#17, ADR 0017)
# Rute notifikasi hanya bekerja atas data milik pemanggil sendiri. Seed kontrol (`env.user_id`
# terisi) membuat data milik pemanggil kontrol; seed serangan membuat data milik user lain di
# tenant A, dan `intact` membuktikan data itu tak tersentuh panggilan member tenant B.
_NTF = "/api/v1/notifications"
_NTF_VIEW = "core.notifications.view"
_EVENT = "system.announcement"
_MARK_TZ = "Pacific/Auckland"


class _Attack:
    """Data yang dibuat seed serangan terakhir (dibaca `intact`)."""

    def __init__(self) -> None:
        self.user_id: UUID | None = None
        self.ids: list[UUID] = []


async def _owner(env: SeedEnv, attack: _Attack) -> UUID:
    if env.user_id is not None:
        return env.user_id
    attack.user_id = (await new_user(env.admin))[0]
    attack.ids = []
    return attack.user_id


async def _seed_notifications(env: SeedEnv, attack: _Attack, count: int) -> list[UUID]:
    user_id = await _owner(env, attack)
    async with tenant_session(env.admin, env.tenant_id) as session:
        rows = [
            Notification(user_id=user_id, event_type=_EVENT, payload={"title": "T", "message": "M"})
            for _ in range(count)
        ]
        session.add_all(rows)
        await session.flush()
        ids = [r.id for r in rows]
        await session.commit()
    if env.user_id is None:
        attack.ids = ids
    return ids


def _unread_intact(attack: _Attack) -> Callable[[SeedEnv], Awaitable[bool]]:
    async def intact(env: SeedEnv) -> bool:
        async with tenant_session(env.admin, env.tenant_id) as session:
            read = await session.scalar(
                sa.select(sa.func.count())
                .select_from(Notification)
                .where(Notification.id.in_(attack.ids), Notification.read_at.is_not(None))
            )
        return read == 0

    return intact


def _ntf_list() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        ids = await _seed_notifications(env, attack, 2)
        return Call("GET", _NTF, ids=tuple(str(i) for i in ids))

    return IsolationSpec(seed=seed, cross_tenant="empty")


def _ntf_unread_count() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_notifications(env, attack, 2)
        return Call("GET", f"{_NTF}/unread-count", ids=('"count":2',))

    return IsolationSpec(seed=seed, cross_tenant="empty")


def _ntf_read_all() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_notifications(env, attack, 2)
        return Call("POST", f"{_NTF}/read-all")

    return IsolationSpec(seed=seed, cross_tenant="self", intact=_unread_intact(attack))


def _ntf_read_one() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        ids = await _seed_notifications(env, attack, 1)
        return Call("POST", f"{_NTF}/{ids[0]}/read")

    return IsolationSpec(seed=seed, cross_tenant="not_found", intact=_unread_intact(attack))


async def _seed_email_off(env: SeedEnv, attack: _Attack) -> UUID:
    user_id = await _owner(env, attack)
    async with tenant_session(env.admin, env.tenant_id) as session:
        session.add(
            NotificationPreference(
                user_id=user_id, event_type=_EVENT, channel="email", enabled=False
            )
        )
        await session.commit()
    return user_id


def _ntf_get_preferences() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_email_off(env, attack)
        # Default email aktif; hanya kontrol (email dimatikan) yang memuat `"email":false`.
        return Call("GET", f"{_NTF}/preferences", ids=('"email":false',))

    return IsolationSpec(seed=seed, cross_tenant="empty")


def _ntf_put_preferences() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_email_off(env, attack)
        body = {"items": [{"event_type": _EVENT, "in_app": True, "email": True}]}
        return Call("PUT", f"{_NTF}/preferences", json=body)

    async def intact(env: SeedEnv) -> bool:
        async with tenant_session(env.admin, env.tenant_id) as session:
            enabled = await session.scalar(
                sa.select(NotificationPreference.enabled).where(
                    NotificationPreference.user_id == attack.user_id,
                    NotificationPreference.channel == "email",
                )
            )
        return enabled is False

    return IsolationSpec(seed=seed, cross_tenant="self", intact=intact)


async def _seed_quiet(env: SeedEnv, attack: _Attack) -> None:
    user_id = await _owner(env, attack)
    async with tenant_session(env.admin, env.tenant_id) as session:
        session.add(
            NotificationSettings(
                user_id=user_id, quiet_start=time(22), quiet_end=time(6), timezone=_MARK_TZ
            )
        )
        await session.commit()


def _ntf_get_quiet() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_quiet(env, attack)
        return Call("GET", f"{_NTF}/quiet-hours", ids=(_MARK_TZ,))

    return IsolationSpec(seed=seed, cross_tenant="empty")


def _ntf_put_quiet() -> IsolationSpec:
    attack = _Attack()

    async def seed(env: SeedEnv) -> Call:
        await _seed_quiet(env, attack)
        body = {"start": "23:00", "end": "05:00", "timezone": "Asia/Tokyo"}
        return Call("PUT", f"{_NTF}/quiet-hours", json=body)

    async def intact(env: SeedEnv) -> bool:
        async with tenant_session(env.admin, env.tenant_id) as session:
            tz = await session.scalar(
                sa.select(NotificationSettings.timezone).where(
                    NotificationSettings.user_id == attack.user_id
                )
            )
        return tz == _MARK_TZ

    return IsolationSpec(seed=seed, cross_tenant="self", intact=intact)


SPECS.update(
    {
        ("GET", _NTF): _ntf_list(),
        ("GET", f"{_NTF}/unread-count"): _ntf_unread_count(),
        ("POST", f"{_NTF}/read-all"): _ntf_read_all(),
        ("POST", f"{_NTF}/{{notification_id}}/read"): _ntf_read_one(),
        ("GET", f"{_NTF}/preferences"): _ntf_get_preferences(),
        ("PUT", f"{_NTF}/preferences"): _ntf_put_preferences(),
        ("GET", f"{_NTF}/quiet-hours"): _ntf_get_quiet(),
        ("PUT", f"{_NTF}/quiet-hours"): _ntf_put_quiet(),
    }
)
