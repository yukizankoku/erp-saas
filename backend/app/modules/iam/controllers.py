"""Endpoint `/api/v1/iam/*`: role dan aktif/nonaktif member (P1-05b, ADR 0008 §9). Controller tipis.

Idempoten (status sama = 200 tanpa event). Guard (bukan diri sendiri, target Owner hanya oleh
Owner, Owner aktif terakhir) ada di service; pelanggaran → 403 / 409 `iam.last_owner`.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.iam.registry import registry
from app.framework.http_version import IfMatch, set_etag
from app.modules.iam import services
from app.modules.iam.access import AccessContext, require_permission
from app.modules.iam.schemas import PermissionMenu, RoleCreate, RolePage, RoleRead, RoleUpdate

router = APIRouter(prefix="/iam", tags=["iam"])

Session = Annotated[AsyncSession, Depends(get_session)]
MemberEditor = Annotated[AccessContext, Depends(require_permission("iam.member.edit"))]
RoleViewer = Annotated[AccessContext, Depends(require_permission("iam.role.view"))]
RoleCreator = Annotated[AccessContext, Depends(require_permission("iam.role.create"))]
RoleEditor = Annotated[AccessContext, Depends(require_permission("iam.role.edit"))]
PageNo = Annotated[int, Query(ge=1, le=10_000)]
PageSize = Annotated[int, Query(ge=1, le=200)]


class MemberStatusRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    status: str
    version: int


async def _set_status(
    session: AsyncSession, access: AccessContext, membership_id: UUID, status: str
) -> MemberStatusRead:
    membership = await services.set_member_status(
        session, actor_id=access.user_id, membership_id=membership_id, status=status
    )
    out = MemberStatusRead.model_validate(membership)
    await session.commit()
    return out


@router.post("/members/{membership_id}/suspend", response_model=MemberStatusRead)
async def suspend_member(
    membership_id: UUID, access: MemberEditor, session: Session
) -> MemberStatusRead:
    return await _set_status(session, access, membership_id, "inactive")


@router.post("/members/{membership_id}/reactivate", response_model=MemberStatusRead)
async def reactivate_member(
    membership_id: UUID, access: MemberEditor, session: Session
) -> MemberStatusRead:
    return await _set_status(session, access, membership_id, "active")


# ------------------------------------------------------------------ role
@router.get("/permissions", response_model=list[PermissionMenu])
async def list_permissions(_: RoleViewer) -> list[PermissionMenu]:
    """Semua permission terdaftar, dikelompokkan per menu (matriks di form role)."""
    return [
        PermissionMenu(module=module, menu=menu, label_key=label_key, actions=list(actions))
        for module, menu, label_key, actions in registry.menus()
    ]


@router.get("/roles", response_model=RolePage)
async def list_roles(
    _: RoleViewer, session: Session, page: PageNo = 1, page_size: PageSize = 50
) -> RolePage:
    result = await services.list_roles(session, page=page, page_size=page_size)
    return RolePage(
        items=[RoleRead.model_validate(role) for role in result.items],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
    )


@router.get("/roles/{role_id}", response_model=RoleRead)
async def get_role(role_id: UUID, _: RoleViewer, session: Session, response: Response) -> RoleRead:
    out = RoleRead.model_validate(await services.get_role(session, role_id))
    set_etag(response, out.version)
    return out


@router.post("/roles", response_model=RoleRead, status_code=status.HTTP_201_CREATED)
async def create_role(
    body: RoleCreate, access: RoleCreator, session: Session, response: Response
) -> RoleRead:
    role = await services.create_role(session, actor_id=access.user_id, **body.model_dump())
    out = RoleRead.model_validate(role)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.patch("/roles/{role_id}", response_model=RoleRead)
async def update_role(
    role_id: UUID,
    body: RoleUpdate,
    access: RoleEditor,
    version: IfMatch,
    session: Session,
    response: Response,
) -> RoleRead:
    role = await services.edit_role(
        session,
        actor_id=access.user_id,
        role_id=role_id,
        values=body.model_dump(exclude_unset=True),
        expected_version=version,
    )
    out = RoleRead.model_validate(role)
    await session.commit()
    set_etag(response, out.version)
    return out
