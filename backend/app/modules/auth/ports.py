"""Port keanggotaan tenant untuk autentikasi (ADR 0008 §4, #3B).

ADR 0008 §1 menetapkan `iam → auth`: modul `auth` tidak boleh mengimpor `iam`. `AuthService`
butuh dua hal yang datanya milik `iam` (keanggotaan ber-RLS) — cek keanggotaan aktif dan daftar
tenant milik user — maka keduanya dideklarasikan di sini sebagai Protocol dan diimplementasikan
oleh `app.modules.iam.tenant_access`, lalu disuntikkan di titik rakit (`app.main.create_app`).
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from app.modules.auth.services import Principal


@dataclass(frozen=True, slots=True)
class TenantSummary:
    tenant_id: UUID
    name: str


class TenantAccessPort(Protocol):
    async def is_active_member(
        self, session: AsyncSession, *, user_id: UUID, tenant_id: UUID
    ) -> bool:
        """Member aktif (tidak terhapus) di tenant berstatus aktif. Tenant tak ada, bukan member,
        member nonaktif, dan tenant nonaktif semuanya `False` (tanpa oracle). Dijalankan di dalam
        konteks tenant sehingga RLS tetap berlaku."""
        ...

    async def list_tenants(
        self, session: AsyncSession, principal: "Principal"
    ) -> list[TenantSummary]:
        """Tenant aktif tempat user pada `principal` menjadi member aktif (hanya miliknya)."""
        ...


def get_tenant_access(request: Request) -> TenantAccessPort | None:
    """Implementasi dari `app.state.tenant_access` (diisi `create_app`); None bila tidak dirakit."""
    access: TenantAccessPort | None = getattr(request.app.state, "tenant_access", None)
    return access
