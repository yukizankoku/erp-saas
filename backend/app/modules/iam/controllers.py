"""Endpoint `/api/v1/iam/members/*`: aktif/nonaktif member (P1-05b, ADR 0008 §9). Controller tipis.

Idempoten (status sama = 200 tanpa event). Guard (bukan diri sendiri, target Owner hanya oleh
Owner, Owner aktif terakhir) ada di service; pelanggaran → 403 / 409 `iam.last_owner`.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.iam import services
from app.modules.iam.access import AccessContext, require_permission

router = APIRouter(prefix="/iam", tags=["iam"])

Session = Annotated[AsyncSession, Depends(get_session)]
MemberEditor = Annotated[AccessContext, Depends(require_permission("iam.member.edit"))]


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
