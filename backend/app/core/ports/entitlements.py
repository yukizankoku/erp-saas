"""Port `Entitlements`: satu API baca paket & batas tenant (ADR 0020 §4).

Semua pemanggil (lampiran, modul, iam, org, import, audit) lewat port ini — tidak membaca
`tenant_plans` langsung. Penegakan memakai port ini: kuota hitungan di
`app/framework/plan_quota.py` (tugas 5) dan mode baca-saja di dependency akses tenant
`app/modules/iam/access.py::_enforce_plan_mode` (tugas 6, dari `current().status`).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from app.core.plans.catalog import Entitlements as PlanEntitlements


@dataclass(frozen=True, slots=True)
class TenantPlan:
    """Paket efektif tenant aktif. `plan_code` None = fail-closed (tanpa baris / kode tak dikenal /
    tanpa konteks tenant): semua batas 0, tanpa modul non-core, status `read_only`."""

    plan_code: str | None
    # Status efektif: `trial` yang sudah lewat `trial_ends_at` → `read_only` (ADR 0020 §4).
    status: str
    trial_ends_at: datetime | None
    limits: PlanEntitlements

    @property
    def fail_closed(self) -> bool:
        return self.plan_code is None


@runtime_checkable
class Entitlements(Protocol):
    async def current(self) -> TenantPlan:
        """Paket efektif tenant konteks (cache per transaksi)."""
        ...

    async def limit(self, key: str) -> int | None:
        """Batas numerik efektif (`None` = tanpa batas). Kunci tak dikenal → `KeyError`."""
        ...

    async def allowed_modules(self) -> frozenset[str]:
        """Allowlist modul non-core paket (core selalu aktif, di luar daftar ini)."""
        ...
