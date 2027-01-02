"""Jurnal manual lewat API (#425, ADR 0024): draft berbaris, posting, dan jurnal balik.

Posting dan pembalikan tetap lewat `JournalService`; di sini akses diperiksa. Jurnal tidak
menyimpan cabang, jadi melihat maupun mengubahnya butuh akses ke seluruh perusahaan. Service tidak
commit: transaksi milik pemanggil."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import get_context
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.document_lines import DocumentLines, LineSet
from app.framework.errors import (
    LineIssue,
    RecordFieldInvalid,
    RecordLinesInvalid,
    RecordNotFound,
    RecordPostedLocked,
    VersionConflict,
)
from app.framework.list_query import ListParams, ListResult
from app.framework.resource import ResourceRepository
from app.framework.ui_meta import lines_of
from app.modules.accounting.journal_schemas import (
    JournalCreate,
    JournalDetail,
    JournalReverse,
    JournalUpdate,
)
from app.modules.accounting.journal_service import JournalService, account_issues, ensure_manual
from app.modules.accounting.locks import ACCOUNTS, company_lock
from app.modules.accounting.models import Journal
from app.modules.org.services import CompanyService


class JournalRepository(ResourceRepository[Journal]):
    model = Journal
    default_sort = ("-entry_date", "-id")


def _whole_companies() -> sa.ColumnElement[bool]:
    ctx = get_context()
    if ctx is None or ctx.scope is None:
        return sa.false()
    if ctx.scope.all:
        return sa.true()
    return Journal.company_id.in_(ctx.scope.full_companies)


class ManualJournalService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.records = JournalRepository(session)
        self.companies = CompanyService(session)
        self.posting = JournalService(session)
        spec = lines_of(Journal)
        assert spec is not None
        self.lines = DocumentLines(session, Journal, spec)

    async def list(
        self, params: ListParams, permissions: frozenset[str], company_id: UUID | None
    ) -> ListResult[Journal]:
        return await self.records.search(
            params, permissions, _whole_companies(), company_id=company_id
        )

    async def get(self, journal_id: UUID) -> Journal:
        record = await self.records.get(journal_id)
        if record is None:
            raise RecordNotFound()
        await self.companies.require_full_company(record.company_id)
        return record

    async def detail(self, journal: Journal) -> JournalDetail:
        found = sa.select(Journal.id).where(
            Journal.tenant_id == await ensure_tenant_bound(self.session),
            Journal.reversal_of_id == journal.id,
            Journal.deleted_at.is_(None),
        )
        return JournalDetail.model_validate(journal).model_copy(
            update={
                "reversed_by_id": await self.session.scalar(found),
                "lines": await self.lines.read(journal.id),
            }
        )

    async def create(self, data: JournalCreate) -> Journal:
        await self.companies.require_full_company(data.company_id)
        values = data.model_dump(exclude={"lines"})
        lines = self.lines.draft([], data.lines)
        await self._check(values["company_id"], lines)
        return await self.records.create(values, attach=self.lines.writer(lines))

    async def update(
        self, journal_id: UUID, data: JournalUpdate, *, expected_version: int
    ) -> Journal:
        record = await self._draft(journal_id, expected_version)
        values = data.model_dump(exclude_unset=True, exclude={"lines"})
        values = {k: v for k, v in values.items() if getattr(record, k) != v}
        lines = self.lines.draft(await self.lines.load(record.id), data.lines)
        await self._check(record.company_id, lines)
        return await self.records.update(
            journal_id,
            values,
            expected_version=expected_version,
            attach=self.lines.writer(lines),
        )

    async def delete(self, journal_id: UUID, *, expected_version: int) -> None:
        await self._draft(journal_id, expected_version)
        await self.records.soft_delete(journal_id, expected_version=expected_version)

    async def post(self, journal_id: UUID, *, expected_version: int) -> Journal:
        await self.get(journal_id)
        return await self.posting.post_draft(journal_id, expected_version=expected_version)

    async def reverse(self, journal_id: UUID, data: JournalReverse) -> Journal:
        # Jurnal balik ditolak `JournalService`; jurnal dari modul lain dibalik lewat dokumennya.
        if (await self.get(journal_id)).source_type is not None:
            raise RecordFieldInvalid("journal_id", "accounting.journal_has_source")
        return await self.posting.reverse(journal_id, data.on, data.reason)

    async def _draft(self, journal_id: UUID, expected_version: int) -> Journal:
        """Draft manual yang boleh diubah, terkunci (404 → 403 → 409 → 422). Baris jurnal dikunci
        sebelum kunci "accounts", urutan yang sama dengan posting."""
        await self.get(journal_id)
        record = await self.records.locked(journal_id)
        if record is None:
            raise RecordNotFound()
        if record.version != expected_version:
            raise VersionConflict()
        if record.status != "draft":
            raise RecordPostedLocked()
        ensure_manual(record)
        return record

    async def _check(self, company_id: UUID, lines: LineSet) -> None:
        """Draft boleh tidak seimbang, tetapi tiap barisnya satu sisi dan akunnya bisa dipakai."""
        # Berbagi: menunggu perubahan/penghapusan akun yang sedang berjalan.
        await company_lock(self.session, ACCOUNTS, company_id, shared=True)
        await self.lines.check_references(lines, company_id)
        issues = [
            LineIssue("accounting.amount_invalid", index)
            for index, row in enumerate(lines.rows)
            if not _one_sided(row)
        ]
        # Hanya akun baru atau berganti: draft tetap bisa disunting setelah akunnya dinonaktifkan.
        changed = [
            (index, row["account_id"])
            for index, (row, source) in enumerate(zip(lines.rows, lines.sources, strict=True))
            if source is None or source.account_id != row["account_id"]
        ]
        issues += await account_issues(self.session, company_id, changed)
        if issues:
            raise RecordLinesInvalid(sorted(issues, key=lambda i: i.row or 0))


def _one_sided(row: Mapping[str, Any]) -> bool:
    return bool((row["debit"] > Decimal(0)) != (row["credit"] > Decimal(0)))
