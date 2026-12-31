"""Schema rute tambahan modul akuntansi (yang lain dihasilkan generator)."""

from uuid import UUID

from pydantic import BaseModel

from app.framework.resource_schemas import CleanInput
from app.modules.accounting.account_templates import TemplateKey


class TemplateInstall(CleanInput):
    company_id: UUID
    template: TemplateKey


class TemplateInstalled(BaseModel):
    created: int
