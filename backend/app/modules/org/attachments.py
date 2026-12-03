"""Pendaftaran akses lampiran untuk induk `org.company` (contoh ADR 0009; modul lain meniru)."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.framework.attachments.access import Action, parent_access
from app.framework.errors import RecordNotFound
from app.modules.org.repositories import CompanyRepository

PARENT_MODEL = "org.company"


class CompanyAttachmentAccess:
    async def check(self, session: AsyncSession, parent_id: UUID, action: Action) -> None:
        # TODO(#64, P1-05): require_permission org.company.read/update per action.
        company = await CompanyRepository(session).get(parent_id)  # tenant-scoped, belum dihapus
        if company is None:
            raise RecordNotFound()


def register_attachment_access() -> None:
    if not parent_access.is_registered(PARENT_MODEL):
        parent_access.register(PARENT_MODEL, CompanyAttachmentAccess())
