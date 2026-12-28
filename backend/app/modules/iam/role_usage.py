"""Pemakaian role oleh modul lain (#271): `iam` tidak mengimpor modul pemakai.

Modul yang menyimpan `role_id` mendaftarkan pemeriksanya di titik rakit (`app/main.py`), dan
menambah pesan `iam.role_in_use.item.<jenis>`. Pemeriksa membaca SELURUH tenant (bukan scope aktor)
dan dipanggil saat baris role terkunci `FOR UPDATE`; penulis rujukan memakai
`services.lock_active_roles` supaya tidak berlomba dengan penghapusan.
"""

from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

RoleUsageCheck = Callable[[AsyncSession, UUID], Awaitable[bool]]

_CHECKS: dict[str, RoleUsageCheck] = {}


def register_role_usage(kind: str, check: RoleUsageCheck) -> None:
    _CHECKS[kind] = check


def registered_role_usages() -> frozenset[str]:
    return frozenset(_CHECKS)


async def used_by_modules(session: AsyncSession, role_id: UUID) -> list[str]:
    return [kind for kind, check in sorted(_CHECKS.items()) if await check(session, role_id)]
