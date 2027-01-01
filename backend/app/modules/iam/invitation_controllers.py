"""Endpoint `/api/v1/iam/invitations/*` (#65, ADR 0008 §11). Controller tipis.

`lookup` & `register` publik (dibatasi token undangan dan batas laju per IP), `accept` untuk user
yang sudah masuk tetapi belum menjadi member tenant itu; sisanya butuh permission."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.iam.markers import allow_when_read_only, authenticated_only, public_endpoint
from app.framework.body_limit import PUBLIC_BODY_BYTES
from app.framework.errors import RecordNotFound, preferred_language
from app.modules.auth.controllers import CurrentPrincipal, Meta, get_auth_service
from app.modules.auth.services import AuthService
from app.modules.iam import invitations
from app.modules.iam.access import AccessContext, require_permission
from app.modules.iam.emails import invitation_url
from app.modules.iam.invitations import PendingInvitation
from app.modules.iam.members import Viewer
from app.modules.iam.rate_limit import LIMIT_IAM_WRITES
from app.modules.iam.schemas import (
    InvitationAccepted,
    InvitationCreate,
    InvitationLink,
    InvitationOfferRead,
    InvitationPage,
    InvitationRead,
    InvitationRegister,
    InvitationToken,
    MemberRoleRef,
    MemberScope,
)
from app.modules.iam.services import MEMBER_CREATE, MEMBER_VIEW, ScopeSpec

router = APIRouter(prefix="/invitations")

Session = Annotated[AsyncSession, Depends(get_session)]
Auth = Annotated[AuthService, Depends(get_auth_service)]
Inviter = Annotated[AccessContext, Depends(require_permission(MEMBER_CREATE))]
MemberViewer = Annotated[AccessContext, Depends(require_permission(MEMBER_VIEW))]


def _read(item: PendingInvitation) -> InvitationRead:
    return InvitationRead(
        id=item.invitation.id,
        email=item.invitation.email,
        scope_all=item.membership.scope_all,
        scopes=[MemberScope.model_validate(scope) for scope in item.scopes],
        roles=[MemberRoleRef.model_validate(role) for role in item.roles],
        invited_by_name=item.invited_by_name,
        created_at=item.invitation.created_at,
        expires_at=item.expires_at,
    )


async def _read_one(session: AsyncSession, access: AccessContext, id: UUID) -> InvitationRead:
    found = await invitations.list_pending(
        session, Viewer.of(access), page=1, page_size=1, invitation_id=id
    )
    if not found.items:
        raise RecordNotFound()
    return _read(found.items[0])


def _lang(request: Request) -> str:
    return preferred_language(request.headers.get("accept-language"))


@router.get("", response_model=InvitationPage)
async def list_invitations(
    access: MemberViewer,
    session: Session,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> InvitationPage:
    """Undangan yang belum diterima, termasuk yang kedaluwarsa (masih memakai kursi)."""
    result = await invitations.list_pending(
        session, Viewer.of(access), page=page, page_size=page_size
    )
    return InvitationPage(
        items=[_read(item) for item in result.items],
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
    )


@router.post(
    "",
    response_model=InvitationRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=LIMIT_IAM_WRITES,
)
async def create_invitation(
    body: InvitationCreate, request: Request, access: Inviter, session: Session, auth: Auth
) -> InvitationRead:
    await auth.enforce_rate("invite-actor", str(access.user_id), invitations.MANAGE_PER_ACTOR)
    invitation = await invitations.invite(
        session,
        auth=auth,
        actor_id=access.user_id,
        email=body.email,
        role_ids=body.role_ids,
        scope_all=body.scope_all,
        scopes=[ScopeSpec(**scope.model_dump()) for scope in body.scopes],
        email_lang=_lang(request) if body.send_email else None,
    )
    out = await _read_one(session, access, invitation.id)
    await session.commit()
    return out


@router.post(
    "/{invitation_id}/resend", response_model=InvitationRead, dependencies=LIMIT_IAM_WRITES
)
async def resend_invitation(
    invitation_id: UUID, request: Request, access: Inviter, session: Session, auth: Auth
) -> InvitationRead:
    await auth.enforce_rate("invite-actor", str(access.user_id), invitations.MANAGE_PER_ACTOR)
    invitation = await invitations.resend(
        session,
        auth=auth,
        actor_id=access.user_id,
        invitation_id=invitation_id,
        email_lang=_lang(request),
    )
    out = await _read_one(session, access, invitation.id)
    await session.commit()
    return out


@router.post("/{invitation_id}/link", response_model=InvitationLink, dependencies=LIMIT_IAM_WRITES)
async def create_invitation_link(
    invitation_id: UUID,
    access: Inviter,
    session: Session,
    auth: Auth,
    settings: Annotated[Settings, Depends(get_settings)],
    response: Response,
) -> InvitationLink:
    """Tautan baru untuk disalin; hanya muncul di respons ini, dan tautan sebelumnya mati."""
    await auth.enforce_rate("invite-actor", str(access.user_id), invitations.MANAGE_PER_ACTOR)
    token, expires_at = await invitations.new_link(
        session, actor_id=access.user_id, invitation_id=invitation_id
    )
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return InvitationLink(url=invitation_url(settings, token), expires_at=expires_at)


@router.delete(
    "/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=LIMIT_IAM_WRITES
)
@allow_when_read_only
async def revoke_invitation(invitation_id: UUID, access: Inviter, session: Session) -> Response:
    """Boleh saat paket baca-saja: hanya mencabut akses, seperti menonaktifkan anggota (#259)."""
    await invitations.revoke(session, actor_id=access.user_id, invitation_id=invitation_id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------------- penerima
@router.post(
    "/lookup",
    response_model=InvitationOfferRead,
    dependencies=[Depends(public_endpoint)],
    max_body_size=PUBLIC_BODY_BYTES,
)
async def look_up_invitation(
    body: InvitationToken, auth: Auth, meta: Meta, response: Response
) -> InvitationOfferRead:
    offer = await invitations.look_up(auth, body.token.get_secret_value(), meta)
    response.headers["Cache-Control"] = "no-store"
    return InvitationOfferRead.model_validate(offer)


@router.post(
    "/register",
    response_model=InvitationAccepted,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(public_endpoint)],
    max_body_size=PUBLIC_BODY_BYTES,
)
async def register_from_invitation(
    body: InvitationRegister, request: Request, auth: Auth, meta: Meta
) -> InvitationAccepted:
    """Buat akun untuk email yang diundang lalu bergabung. Tanpa sesi: masuk seperti biasa."""
    tenant_id = await invitations.register(
        auth,
        body.token.get_secret_value(),
        full_name=body.full_name,
        password=body.password.get_secret_value(),
        meta=meta,
        lang=_lang(request),
    )
    return InvitationAccepted(tenant_id=tenant_id)


@router.post(
    "/accept",
    response_model=InvitationAccepted,
    dependencies=[Depends(authenticated_only), *LIMIT_IAM_WRITES],
    max_body_size=PUBLIC_BODY_BYTES,
)
async def accept_invitation(
    body: InvitationToken, principal: CurrentPrincipal, auth: Auth, meta: Meta
) -> InvitationAccepted:
    tenant_id = await invitations.join(
        auth, body.token.get_secret_value(), principal=principal, meta=meta
    )
    return InvitationAccepted(tenant_id=tenant_id)
