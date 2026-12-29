"""Pendaftaran akses lampiran untuk induk `org.company` (contoh ADR 0009; modul lain meniru)."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.framework.attachments.access import Action, Caller, parent_access
from app.framework.errors import PermissionDenied, RecordNotFound, ScopeDenied
from app.modules.org.repositories import CompanyRepository

PARENT_MODEL = "org.company"
_REQUIRED = {"read": "org.company.view", "write": "org.company.edit"}


class CompanyAttachmentAccess:
    async def check(
        self, session: AsyncSession, parent_id: UUID, action: Action, caller: Caller
    ) -> None:
        # Permission DULU (tanpa memuat induk → tanpa oracle keberadaan company).
        if _REQUIRED[action] not in caller.permissions:
            raise PermissionDenied()
        company = await CompanyRepository(session).get(parent_id)  # tenant-scoped, belum dihapus
        if company is None or not caller.scope.can_access_company(parent_id):
            raise RecordNotFound()  # tak ada / tenant lain / di luar DataScope → sama
        full = caller.scope.all or parent_id in caller.scope.full_companies
        if action == "write" and not full:
            raise ScopeDenied()  # sama dengan mengubah profil company


def register_attachment_access() -> None:
    if not parent_access.is_registered(PARENT_MODEL):
        parent_access.register(PARENT_MODEL, CompanyAttachmentAccess())
