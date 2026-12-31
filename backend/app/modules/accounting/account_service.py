"""Aturan bisnis accounting.account: susunan akun bertingkat dan template (ACC-01, ADR 0023 §4)."""

from collections.abc import Collection, Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import (
    AccountsAlreadyExist,
    RecordFieldInvalid,
    RecordReferenceInvalid,
)
from app.framework.plan_quota import prepare_quota_lock
from app.framework.resource import ResourceService
from app.framework.resource_registry import check_references
from app.modules.accounting.account_templates import TEMPLATES, TemplateKey
from app.modules.accounting.account_types import CLASS_OF
from app.modules.accounting.generated.models import Account
from app.modules.accounting.generated.repositories import AccountRepository
from app.modules.accounting.generated.schemas import AccountCreate, AccountUpdate

MAX_LEVELS = 6
_STRUCTURE = frozenset({"account_type", "parent_id", "is_group"})


class AccountService(ResourceService[Account, AccountCreate, AccountUpdate]):
    """Induk selalu akun kelompok dengan kelompok jenis yang sama, tanpa putaran, dan paling dalam
    `MAX_LEVELS` tingkat. Akun di Recycle Bin ikut dihitung: ia bisa dipulihkan kapan saja."""

    repository = AccountRepository

    async def validate(self, values: Mapping[str, Any], record: Account | None) -> None:
        if record is not None and not _STRUCTURE & set(values):
            return

        def value(name: str) -> Any:
            return values[name] if name in values else getattr(record, name, None)

        parent_id: UUID | None = value("parent_id")
        if record is None and parent_id is None:
            return
        await self._lock_chart(value("company_id"))
        account_class = CLASS_OF[value("account_type")]
        below = 0
        if record is not None:
            below = await self._check_children(record.id, value("is_group"), account_class)
        await self._check_parents(parent_id, record, account_class, below)

    async def install_template(self, company_id: UUID, key: TemplateKey, language: str) -> int:
        """Pasang template ke perusahaan yang belum punya akun; mengembalikan jumlah akun."""
        self.records.check_create_scope({"company_id": company_id})
        await check_references(self.session, Account, {"company_id": company_id}, company_id)
        await self._lock_chart(company_id)
        tenant_id = await ensure_tenant_bound(self.session)
        taken = sa.exists().where(
            Account.tenant_id == tenant_id,
            Account.company_id == company_id,
            Account.deleted_at.is_(None),
        )
        if await self.session.scalar(sa.select(taken)):
            raise AccountsAlreadyExist()
        groups: dict[str, UUID] = {}
        for line in TEMPLATES[key]:
            account = await self.records.create(
                {
                    "company_id": company_id,
                    "code": line.code,
                    "name": line.id if language == "id" else line.en,
                    "account_type": line.type,
                    "parent_id": groups[line.parent] if line.parent else None,
                    "is_group": line.is_group,
                }
            )
            if line.is_group:
                groups[line.code] = account.id
        return len(TEMPLATES[key])

    async def _lock_chart(self, company_id: UUID) -> None:
        """Satu perubahan susunan akun per perusahaan pada satu waktu: dua pemindahan bersamaan
        bisa saling menjadikan yang lain induknya. Tunggu dibatasi 3 detik (409)."""
        tenant_id = await ensure_tenant_bound(self.session)
        await prepare_quota_lock(self.session, "chart of accounts")
        await self.session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"accounting.accounts:{tenant_id}:{company_id}"},
        )

    async def _check_parents(
        self, parent_id: UUID | None, record: Account | None, account_class: str, below: int
    ) -> None:
        levels, next_id = 1 + below, parent_id
        while next_id is not None:
            if record is not None and next_id == record.id:
                raise RecordFieldInvalid("parent_id", "accounting.parent_loop")
            levels += 1
            if levels > MAX_LEVELS:
                raise RecordFieldInvalid("parent_id", "accounting.too_many_levels")
            stmt = self.records.select().where(Account.id == next_id)
            rows = await self.session.scalars(stmt.execution_options(populate_existing=True))
            parent = rows.one_or_none()
            if parent is None:
                raise RecordReferenceInvalid()
            if next_id == parent_id:
                if not parent.is_group:
                    raise RecordFieldInvalid("parent_id", "accounting.parent_not_group")
                if CLASS_OF[parent.account_type] != account_class:
                    raise RecordFieldInvalid("parent_id", "accounting.parent_other_class")
            next_id = parent.parent_id

    async def _check_children(self, account_id: UUID, is_group: bool, account_class: str) -> int:
        """Jumlah tingkat di bawah akun ini."""
        children = await self._children([account_id])
        if children and not is_group:
            raise RecordFieldInvalid("is_group", "accounting.group_has_children")
        if any(CLASS_OF[kind] != account_class for kind in children.values()):
            raise RecordFieldInvalid("account_type", "accounting.children_other_class")
        below = 0
        while children and below < MAX_LEVELS:
            below += 1
            children = await self._children(children)
        return below

    async def _children(self, parents: Collection[UUID]) -> dict[UUID, str]:
        tenant_id = await ensure_tenant_bound(self.session)
        stmt = sa.select(Account.id, Account.account_type).where(
            Account.tenant_id == tenant_id, Account.parent_id.in_(parents)
        )
        return {row.id: row.account_type for row in await self.session.execute(stmt)}
