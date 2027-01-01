"""Endpoint `/api/v1/iam/*`: role dan member (P1-05b, ADR 0008 §9). Controller tipis.

Suspend/reactivate idempoten (status sama = 200 tanpa event). Guard (bukan diri sendiri, target
Owner hanya oleh Owner, Owner aktif terakhir) ada di service; pelanggaran → 403 / 409
`iam.last_owner`.
"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.iam.markers import allow_when_read_only
from app.core.iam.registry import registry
from app.framework.errors import InvalidInput
from app.framework.http_version import IfMatch, set_etag
from app.modules.auth.controllers import PHOTO_CONTENT
from app.modules.auth.photos import photo_response
from app.modules.iam import members, services
from app.modules.iam.access import AccessContext, require_permission
from app.modules.iam.invitation_controllers import router as invitation_router
from app.modules.iam.rate_limit import LIMIT_IAM_WRITES
from app.modules.iam.schemas import (
    MemberListItem,
    MemberPage,
    MemberRead,
    MemberRoleRead,
    MemberRoleRef,
    MemberRolesUpdate,
    MemberScope,
    MemberScopesUpdate,
    PermissionMenu,
    RoleCreate,
    RolePage,
    RoleRead,
    RoleUpdate,
)
from app.modules.iam.services import ScopeSpec
from app.modules.iam.signup_controllers import router as signup_router

router = APIRouter(prefix="/iam", tags=["iam"])
router.include_router(invitation_router)
router.include_router(signup_router)

Session = Annotated[AsyncSession, Depends(get_session)]
MemberViewer = Annotated[AccessContext, Depends(require_permission("iam.member.view"))]
MemberEditor = Annotated[AccessContext, Depends(require_permission("iam.member.edit"))]
RoleViewer = Annotated[AccessContext, Depends(require_permission("iam.role.view"))]
RoleCreator = Annotated[AccessContext, Depends(require_permission("iam.role.create"))]
RoleEditor = Annotated[AccessContext, Depends(require_permission("iam.role.edit"))]
RoleDeleter = Annotated[AccessContext, Depends(require_permission("iam.role.delete"))]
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


async def _member_read(
    session: AsyncSession, access: AccessContext, membership_id: UUID, response: Response
) -> MemberRead:
    member, scopes = await members.get_member(session, members.Viewer.of(access), membership_id)
    m = member.membership
    set_etag(response, m.version)
    return MemberRead(
        id=m.id,
        user_id=member.user_id,
        full_name=member.full_name,
        email=member.email,
        status=m.status,
        scope_all=m.scope_all,
        scopes=[MemberScope.model_validate(scope) for scope in scopes],
        roles=[MemberRoleRead.model_validate(role) for role in member.roles],
        photo_updated_at=member.photo_updated_at,
        created_at=m.created_at,
        updated_at=m.updated_at,
        version=m.version,
    )


@router.get("/members", response_model=MemberPage)
async def list_members(
    access: MemberViewer,
    session: Session,
    page: PageNo = 1,
    page_size: PageSize = 50,
    q: Annotated[str | None, Query(max_length=100)] = None,
    status: Literal["active", "inactive"] | None = None,
) -> MemberPage:
    """Member dalam jangkauan pemanggil; `q` mencari nama dan email."""
    if q and "\x00" in q:  # ditolak PostgreSQL → 500 bila lolos
        raise InvalidInput()
    result = await members.list_members(
        session, members.Viewer.of(access), page=page, page_size=page_size, q=q, status=status
    )
    return MemberPage(
        items=[
            MemberListItem(
                id=item.membership.id,
                user_id=item.user_id,
                full_name=item.full_name,
                email=item.email,
                status=item.membership.status,
                scope_all=item.membership.scope_all,
                roles=[MemberRoleRef.model_validate(role) for role in item.roles],
                version=item.membership.version,
            )
            for item in result.items
        ],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
    )


@router.get("/members/{membership_id}", response_model=MemberRead)
async def get_member(
    membership_id: UUID, access: MemberViewer, session: Session, response: Response
) -> MemberRead:
    return await _member_read(session, access, membership_id, response)


@router.get("/members/{membership_id}/photo", response_class=Response, responses=PHOTO_CONTENT)
async def get_member_photo(membership_id: UUID, access: MemberViewer, session: Session) -> Response:
    viewer = members.Viewer.of(access)
    return photo_response(await members.member_photo(session, viewer, membership_id))


@router.put(
    "/members/{membership_id}/roles", response_model=MemberRead, dependencies=LIMIT_IAM_WRITES
)
async def replace_member_roles(
    membership_id: UUID,
    body: MemberRolesUpdate,
    access: MemberEditor,
    version: IfMatch,
    session: Session,
    response: Response,
) -> MemberRead:
    await services.replace_member_roles(
        session,
        actor_id=access.user_id,
        membership_id=membership_id,
        role_ids=body.role_ids,
        expected_version=version,
    )
    out = await _member_read(session, access, membership_id, response)
    await session.commit()
    return out


@router.put(
    "/members/{membership_id}/scopes", response_model=MemberRead, dependencies=LIMIT_IAM_WRITES
)
async def replace_member_scopes(
    membership_id: UUID,
    body: MemberScopesUpdate,
    access: MemberEditor,
    version: IfMatch,
    session: Session,
    response: Response,
) -> MemberRead:
    await services.replace_member_scopes(
        session,
        actor_id=access.user_id,
        membership_id=membership_id,
        scope_all=body.scope_all,
        scopes=[ScopeSpec(**scope.model_dump()) for scope in body.scopes],
        expected_version=version,
    )
    out = await _member_read(session, access, membership_id, response)
    await session.commit()
    return out


@router.post(
    "/members/{membership_id}/suspend",
    response_model=MemberStatusRead,
    dependencies=LIMIT_IAM_WRITES,
)
@allow_when_read_only  # hanya mencabut akses, mis. karyawan keluar (ADR 0020 §6, #259)
async def suspend_member(
    membership_id: UUID, access: MemberEditor, session: Session
) -> MemberStatusRead:
    return await _set_status(session, access, membership_id, "inactive")


@router.post(
    "/members/{membership_id}/reactivate",
    response_model=MemberStatusRead,
    dependencies=LIMIT_IAM_WRITES,
)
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


@router.post(
    "/roles",
    response_model=RoleRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=LIMIT_IAM_WRITES,
)
async def create_role(
    body: RoleCreate, access: RoleCreator, session: Session, response: Response
) -> RoleRead:
    role = await services.add_role(session, actor_id=access.user_id, **body.model_dump())
    out = RoleRead.model_validate(role)
    await session.commit()
    set_etag(response, out.version)
    return out


@router.patch("/roles/{role_id}", response_model=RoleRead, dependencies=LIMIT_IAM_WRITES)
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


@router.delete(
    "/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=LIMIT_IAM_WRITES
)
async def delete_role(
    role_id: UUID, access: RoleDeleter, version: IfMatch, session: Session
) -> Response:
    """Hanya role yang tidak dipakai: 409 `iam.role_in_use` menyebut tempat pemakaiannya."""
    await services.delete_role(
        session, actor_id=access.user_id, role_id=role_id, expected_version=version
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
