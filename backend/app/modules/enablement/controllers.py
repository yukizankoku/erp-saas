"""Endpoint `/api/v1/modules/*`: menu dinamis + aktivasi modul (P1-07, PRD §7.3/§6.3, ADR 0012 B).

`GET /menu` cukup keanggotaan tenant (`require_member`; isi disaring permission user). Daftar modul
butuh `core.modules.view`; mengubah butuh `core.modules.configure`. `X-Company-Id` opsional.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.modules.registry import ModuleRegistry
from app.modules.enablement.errors import ModuleUnknown
from app.modules.enablement.permissions import MODULES_CONFIGURE, MODULES_VIEW
from app.modules.enablement.schemas import MenuNodeRead, ModuleEnabledUpdate, ModuleRead
from app.modules.enablement.service import ModuleService
from app.modules.iam.access import (
    AccessContext,
    match_active_company,
    require_member,
    require_permission,
)
from app.modules.registry import module_registry

router = APIRouter(prefix="/modules", tags=["modules"])

Session = Annotated[AsyncSession, Depends(get_session)]


def get_module_registry() -> ModuleRegistry:
    """Registry aplikasi; di-override test agar bisa memuat modul non-core."""
    return module_registry


Registry = Annotated[ModuleRegistry, Depends(get_module_registry)]


def _read(
    registry: ModuleRegistry, key: str, tenant_on: frozenset[str], scope_on: frozenset[str],
    with_company: bool,
) -> ModuleRead:  # fmt: skip
    m = registry.get(key)
    assert m is not None
    return ModuleRead(
        key=m.key,
        name=m.name,
        version=m.version,
        icon=m.icon,
        core=m.core,
        depends_on=list(m.depends_on),
        enabled=key in tenant_on,
        company_enabled=(key in scope_on) if with_company else None,
    )


@router.get(
    "/menu",
    response_model=list[MenuNodeRead],
)
async def get_menu(
    access: Annotated[AccessContext, Depends(require_member())],
    session: Session,
    registry: Registry,
) -> list[MenuNodeRead]:
    # strict_unscoped: sama dengan `require_module` (fail-closed tanpa company terpilih).
    nodes = await ModuleService(session, registry).menu_for(
        access.permissions, access.company_id, strict_unscoped=True
    )
    return [MenuNodeRead.from_node(n) for n in nodes]


@router.get("", response_model=list[ModuleRead])
async def list_modules(
    access: Annotated[AccessContext, Depends(require_permission(MODULES_VIEW))],
    session: Session,
    registry: Registry,
) -> list[ModuleRead]:
    tenant_on, scope_on = await ModuleService(session, registry).states(access.company_id)
    with_company = access.company_id is not None
    return [_read(registry, m.key, tenant_on, scope_on, with_company) for m in registry.manifests()]


@router.put("/{module_code}/enabled", response_model=ModuleRead)
async def set_module_enabled(
    module_code: str,
    body: ModuleEnabledUpdate,
    access: Annotated[AccessContext, Depends(require_permission(MODULES_CONFIGURE))],
    session: Session,
    registry: Registry,
) -> ModuleRead:
    if registry.get(module_code) is None:
        raise ModuleUnknown()
    if body.company_id is not None:
        match_active_company(access, body.company_id)
    service = ModuleService(session, registry)
    await service.set_enabled(
        module_code, body.enabled, body.company_id, permissions=access.permissions
    )
    await session.commit()
    company_id = body.company_id or access.company_id
    tenant_on, scope_on = await service.states(company_id)
    return _read(registry, module_code, tenant_on, scope_on, company_id is not None)
