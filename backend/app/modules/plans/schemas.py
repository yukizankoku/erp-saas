"""Schema respons `GET /tenant/plan` (ADR 0020 §9). `overrides` mentah tidak pernah diekspos."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

PlanStatus = Literal["trial", "active", "read_only", "archived", "purge_pending"]


class PlanLimits(BaseModel):
    """Batas efektif; `None` = tanpa batas. Field wajib (tanpa default) agar selalu dikirim."""

    max_users: int | None
    max_companies: int | None
    max_branches: int | None
    max_warehouses: int | None
    attachment_bytes: int | None
    audit_retention_days: int | None
    import_max_rows: int | None
    modules: list[str]


class PlanUsage(BaseModel):
    users: int
    companies: int
    branches: int
    warehouses: int
    attachment_bytes: int


class TenantPlanRead(BaseModel):
    plan_code: str | None  # None = fail-closed (tenant tanpa paket)
    status: PlanStatus
    trial_ends_at: datetime | None
    limits: PlanLimits
    usage: PlanUsage
