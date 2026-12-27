"""Skema respons HTTP audit (read-only). `tenant_id`, `details`, `request_id` tidak diekspos."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class AuditEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    occurred_at: datetime
    action: str
    entity_type: str | None
    entity_id: UUID | None
    company_id: UUID | None
    actor_user_id: UUID | None
    # Nama anggota tenant ini; None = sistem, atau aktor bukan (lagi) anggota.
    actor_name: str | None = None
    source: str
    ip: str | None
    user_agent: str | None
    # Diff yang sudah diredaksi saat penulisan (nilai sensitif = "[redacted]").
    changes: dict[str, Any] | None


class AuditPageRead(BaseModel):
    items: list[AuditEventRead]
    next_cursor: str | None
