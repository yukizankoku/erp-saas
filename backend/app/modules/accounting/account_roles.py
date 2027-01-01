"""Peran akun (ACC-03, ADR 0023 §4): modul asal mengirim peran, akunnya diatur per perusahaan.

Semua pembacaan di sini sengaja tanpa scope data pengguna: akun atau pemetaan yang tidak terlihat
tidak boleh mengubah hasil. Tenant tetap wajib.
"""

from collections.abc import Collection
from types import MappingProxyType
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordFieldInvalid, RecordReferenceInvalid
from app.framework.repository import TenantRepository
from app.modules.accounting.generated.models import Account
from app.modules.accounting.locks import ACCOUNTS, company_lock
from app.modules.accounting.models import AccountRole
from app.modules.org.services import CompanyService

# Peran → jenis akun yang diizinkan.
ROLE_TYPES = MappingProxyType(
    {
        "receivable": frozenset({"receivable"}),
        "payable": frozenset({"payable"}),
        "inventory": frozenset({"inventory"}),
        "sales": frozenset({"revenue"}),
        "cost_of_sales": frozenset({"cost_of_sales"}),
        "tax_output": frozenset({"other_current_liability"}),
        "tax_input": frozenset({"other_current_asset"}),
        "retained_earnings": frozenset({"equity"}),
    }
)


async def find_accounts(
    session: AsyncSession, company_id: UUID, ids: Collection[UUID]
) -> dict[UUID, Account]:
    """Akun aktif (belum dihapus) milik perusahaan ini, keadaan terbaru."""
    tenant_id = await ensure_tenant_bound(session)
    stmt = sa.select(Account).where(
        Account.tenant_id == tenant_id,
        Account.company_id == company_id,
        Account.deleted_at.is_(None),
        Account.id.in_(ids),
    )
    rows = await session.scalars(stmt.execution_options(populate_existing=True))
    return {row.id: row for row in rows}


async def mapped_roles(session: AsyncSession, company_id: UUID) -> dict[str, AccountRole]:
    tenant_id = await ensure_tenant_bound(session)
    stmt = sa.select(AccountRole).where(
        AccountRole.tenant_id == tenant_id,
        AccountRole.company_id == company_id,
        AccountRole.deleted_at.is_(None),
    )
    rows = await session.scalars(stmt.execution_options(populate_existing=True))
    return {row.role: row for row in rows}


def ensure_postable(account: Account, field: str) -> None:
    if account.is_group:
        raise RecordFieldInvalid(field, "accounting.account_group")
    if account.is_inactive:
        raise RecordFieldInvalid(field, "accounting.account_inactive")


class AccountRoleRepository(TenantRepository[AccountRole]):
    model = AccountRole


class AccountRoleService:
    """Service tidak commit: transaksi milik pemanggil."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.records = AccountRoleRepository(session)
        self.companies = CompanyService(session)

    async def roles(self, company_id: UUID) -> dict[str, UUID]:
        await self.companies.get(company_id)  # 404 di luar cakupan
        found = await mapped_roles(self.session, company_id)
        return {role: row.account_id for role, row in found.items()}

    async def set_role(self, company_id: UUID, role: str, account_id: UUID) -> None:
        """Butuh akses ke seluruh perusahaan, bukan satu cabang."""
        await self.companies.require_full_company(company_id)
        if role not in ROLE_TYPES:
            raise RecordFieldInvalid("role", "accounting.role_unknown")
        # Eksklusif: menunggu posting serta penghapusan/perubahan akun yang sedang berjalan.
        await company_lock(self.session, ACCOUNTS, company_id)
        account = (await find_accounts(self.session, company_id, [account_id])).get(account_id)
        if account is None:
            raise RecordReferenceInvalid()
        ensure_postable(account, "account_id")
        if account.account_type not in ROLE_TYPES[role]:
            raise RecordFieldInvalid("account_id", "accounting.role_account_type")
        current = (await mapped_roles(self.session, company_id)).get(role)
        if current is None:
            values = {"company_id": company_id, "role": role, "account_id": account_id}
            await self.records.create(values)
        elif current.account_id != account_id:
            await self.records.update(
                current.id, {"account_id": account_id}, expected_version=current.version
            )
