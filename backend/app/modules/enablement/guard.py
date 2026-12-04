"""`require_module("key")`: dependency penjaga route modul non-core (ADR 0012 §4).

Fail-closed: modul nonaktif, key tak terdaftar di tenant, atau konteks tenant belum ada → 404.
Tanpa company terpilih (`X-Company-Id` kosong) modul yang dinonaktifkan di company mana pun pada
tenant juga 404 (fail-closed; ADR 0012 §4).
Pasang SETELAH `require_permission(...)` pada parameter endpoint (permission-lah yang menetapkan
konteks tenant/company); dependency tingkat router berjalan lebih dulu dan akan selalu 404.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.modules.registry import ModuleRegistry
from app.core.tenancy.context import get_context
from app.modules.enablement.errors import ModuleDisabled
from app.modules.enablement.service import ModuleService
from app.modules.registry import module_registry

MODULE_ATTR = "__required_module__"


def require_module(
    key: str, *, registry: ModuleRegistry | None = None
) -> Callable[..., Awaitable[None]]:
    """`registry` hanya untuk test (default: registry aplikasi)."""
    registry = registry or module_registry
    if registry.get(key) is None:
        raise ValueError(f"module is not registered: {key!r}")

    async def dependency(session: Annotated[AsyncSession, Depends(get_session)]) -> None:
        ctx = get_context()
        if ctx is None:
            raise ModuleDisabled()
        if key not in await ModuleService(session, registry).enabled_modules(
            ctx.company_id, strict_unscoped=True
        ):
            raise ModuleDisabled()

    setattr(dependency, MODULE_ATTR, key)
    return dependency
