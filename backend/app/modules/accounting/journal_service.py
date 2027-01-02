"""Satu-satunya pintu posting jurnal (ACC-02/ACC-03, ADR 0023 §4).

Service tidak commit: jurnal ikut transaksi pemanggil, jadi dokumen asal dan jurnalnya tersimpan
bersama atau batal bersama. Galat membatalkan seluruh jurnalnya (savepoint), jadi tidak ada draft
yang tertinggal memegang asalnya walau pemanggil menangkap galat itu lalu commit.

Izin dan akses ke perusahaan (serta cabang dokumen asalnya) adalah tugas PEMANGGIL: pengguna satu
cabang boleh memposting fakturnya, dan kunci periode, akun, serta peran dibaca tanpa scope data.

Urutan kunci: jurnal asli (hanya `reverse`) → periode (berbagi) → "accounts" (berbagi) → indeks
unik jurnal → seri dan counter nomor → akun (FOR SHARE, oleh trigger).
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import current_user_id
from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import (
    TRANSIENT_LOCK_SQLSTATES,
    AccountRoleUnmapped,
    CodeConflict,
    JournalAlreadyReversed,
    JournalSourcePosted,
    LineIssue,
    RecordFieldInvalid,
    RecordLinesInvalid,
    RecordNotFound,
    RecordPostedLocked,
    RecordReferenceInvalid,
    VersionConflict,
)
from app.framework.plan_quota import prepare_quota_lock
from app.framework.recycle import violation
from app.framework.repository import FOREIGN_KEY_VIOLATION
from app.framework.resource_registry import register_numbered_document
from app.modules.accounting.account_roles import (
    ROLE_TYPES,
    ensure_postable,
    find_accounts,
    mapped_roles,
)
from app.modules.accounting.locks import ACCOUNTS, company_lock
from app.modules.accounting.models import Journal, JournalLine
from app.modules.accounting.period_service import ensure_period_open
from app.modules.numbering.errors import JournalSeriesMissing, SeriesUnavailable
from app.modules.numbering.service import NumberingService
from app.modules.org.services import CompanyService

DOC_TYPE = "accounting.journal"  # seri penomoran
register_numbered_document(DOC_TYPE)
_STEP = Decimal("0.0001")
_LIMIT = Decimal(10) ** 16  # NUMERIC(20,4)
_SOURCE_MAX = 64


@dataclass(frozen=True, slots=True)
class Source:
    """Dokumen asal; satu (`type`, `id`, `event`) paling banyak satu jurnal per perusahaan, juga
    setelah jurnalnya dibalik: posting ulang memakai `event` lain."""

    type: str
    id: UUID
    event: str


@dataclass(frozen=True, slots=True)
class Entry:
    """Satu sisi jurnal dalam mata uang fungsional. `account` = id akun atau nama peran."""

    account: UUID | str
    debit: Decimal = Decimal(0)
    credit: Decimal = Decimal(0)
    description: str | None = None


def _amount(value: object) -> Decimal:
    """Tanpa pembulatan diam-diam dan tanpa float."""
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise RecordFieldInvalid("entries", "accounting.amount_invalid")
    amount = Decimal(value)
    if not amount.is_finite() or amount < 0:
        raise RecordFieldInvalid("entries", "accounting.amount_invalid")
    if amount >= _LIMIT:
        raise RecordFieldInvalid("entries", "accounting.amount_range")
    if amount != amount.quantize(_STEP):
        raise RecordFieldInvalid("entries", "accounting.amount_precision")
    return amount


def _checked(entries: Sequence[Entry]) -> list[Entry]:
    if len(entries) < 2:
        raise RecordFieldInvalid("entries", "accounting.entries_too_few")
    lines = [Entry(e.account, _amount(e.debit), _amount(e.credit), e.description) for e in entries]
    if any((line.debit > 0) == (line.credit > 0) for line in lines):
        raise RecordFieldInvalid("entries", "accounting.amount_invalid")
    if sum(line.debit for line in lines) != sum(line.credit for line in lines):
        raise RecordFieldInvalid("entries", "accounting.unbalanced")
    return lines


@asynccontextmanager
async def _all_or_nothing(session: AsyncSession) -> AsyncIterator[None]:
    """Savepoint, dan galat database yang bisa terjadi karena balapan → RecordError berkode."""
    await ensure_tenant_bound(session)
    await session.flush()  # galat tulisan tertunda milik pemanggil keluar apa adanya
    try:
        async with session.begin_nested():
            yield
    except IntegrityError as exc:
        match violation(exc, "constraint_name"):
            case "uq_accounting_journals_source":
                raise JournalSourcePosted() from exc
            case "uq_accounting_journals_reversal_of":
                raise JournalAlreadyReversed() from exc
            case "uq_accounting_journals_number":
                raise CodeConflict() from exc
        if getattr(exc.orig, "sqlstate", None) == FOREIGN_KEY_VIOLATION:
            raise RecordReferenceInvalid() from exc
        raise
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in TRANSIENT_LOCK_SQLSTATES:
            raise VersionConflict() from exc  # boleh diulang
        raise


def ensure_manual(journal: Journal) -> None:
    """Jurnal dari modul lain (berasal) atau jurnal balik tidak diubah lewat jurnal manual."""
    if journal.source_type is not None or journal.reversal_of_id is not None:
        raise RecordFieldInvalid("journal_id", "accounting.journal_has_source")


async def account_issues(
    session: AsyncSession, company_id: UUID, rows: Sequence[tuple[int, UUID]]
) -> list[LineIssue]:
    """`rows` = (indeks baris, akun): akun harus ada di perusahaan ini dan bisa diposting."""
    accounts = await find_accounts(session, company_id, {account for _, account in rows})
    issues = []
    for index, account_id in rows:
        account = accounts.get(account_id)
        if account is None:
            reason = "record.reference_invalid"
        elif account.is_group:
            reason = "accounting.account_group"
        elif account.is_inactive:
            reason = "accounting.account_inactive"
        else:
            continue
        issues.append(LineIssue(reason, index, "account_id"))
    return issues


class JournalService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def post(
        self,
        company_id: UUID,
        entry_date: date,
        entries: Sequence[Entry],
        source: Source | None = None,
        memo: str | None = None,
    ) -> Journal:
        """Simpan jurnal terposting bernomor."""
        lines = _checked(entries)
        if source is not None and not (
            0 < len(source.type) <= _SOURCE_MAX and 0 < len(source.event) <= _SOURCE_MAX
        ):
            raise RecordFieldInvalid("source", "accounting.source_invalid")
        async with _all_or_nothing(self.session):
            company = await CompanyService(self.session).get(company_id)
            await ensure_period_open(self.session, company_id, entry_date)
            await company_lock(self.session, ACCOUNTS, company_id, shared=True)
            journal = Journal(
                company_id=company_id,
                entry_date=entry_date,
                memo=memo,
                source_type=source.type if source else None,
                source_id=source.id if source else None,
                source_event=source.event if source else None,
            )
            resolved = await self._resolve(company_id, lines)
            return await self._write(journal, company.timezone, resolved)

    async def post_draft(self, journal_id: UUID, *, expected_version: int) -> Journal:
        """Posting draft tersimpan (jurnal manual). Akses diperiksa pemanggil. Baris dikunci lebih
        dulu, jadi yang diposting persis versi yang dilihat pemanggil."""
        async with _all_or_nothing(self.session):
            journal = await self._locked(journal_id)
            company = await CompanyService(self.session).get(journal.company_id)
            if journal.version != expected_version:
                raise VersionConflict()
            if journal.status != "draft":
                raise RecordPostedLocked()
            ensure_manual(journal)
            lines = await self._lines(journal)
            if len(lines) < 2:
                raise RecordLinesInvalid([LineIssue("accounting.entries_too_few")])
            if sum(line.debit for line in lines) != sum(line.credit for line in lines):
                raise RecordLinesInvalid([LineIssue("accounting.unbalanced")])
            await ensure_period_open(self.session, company.id, journal.entry_date)
            await company_lock(self.session, ACCOUNTS, company.id, shared=True)
            rows = [(index, line.account_id) for index, line in enumerate(lines)]
            if issues := await account_issues(self.session, company.id, rows):
                raise RecordLinesInvalid(issues)
            await self._number(journal, company.timezone)
            return journal

    async def reverse(self, journal_id: UUID, on: date, memo: str | None = None) -> Journal:
        """Jurnal balik bertanggal `on`: debit dan kredit ditukar persis. Akun yang kini nonaktif
        tetap dipakai. Jurnal balik tidak bisa dibalik; koreksinya jurnal baru. Jurnal tidak
        menyimpan cabang, jadi akses ke cabang dokumen asalnya diperiksa pemanggil."""
        async with _all_or_nothing(self.session):
            original = await self._locked(journal_id)
            # Diperiksa pertama: di luar cakupan selalu 404, tanpa membocorkan keadaannya.
            company = await CompanyService(self.session).get(original.company_id)
            if original.status != "posted":
                raise RecordFieldInvalid("journal_id", "accounting.journal_not_posted")
            if original.reversal_of_id is not None:
                raise RecordFieldInvalid("journal_id", "accounting.reversal_of_reversal")
            if await self._is_reversed(original):
                raise JournalAlreadyReversed()
            if on < original.entry_date:
                raise RecordFieldInvalid("on", "accounting.reversal_before_entry")
            await ensure_period_open(self.session, company.id, on)
            await company_lock(self.session, ACCOUNTS, company.id, shared=True)
            lines = [
                Entry(line.account_id, line.credit, line.debit, line.description)
                for line in await self._lines(original)
            ]
            journal = Journal(
                company_id=company.id, entry_date=on, memo=memo, reversal_of_id=original.id
            )
            return await self._write(journal, company.timezone, lines)

    async def _resolve(self, company_id: UUID, lines: Sequence[Entry]) -> list[Entry]:
        """Peran → akun, lalu pastikan semua akun bisa dipakai."""
        roles = await mapped_roles(self.session, company_id)
        resolved: list[Entry] = []
        for line in lines:
            account = line.account
            if isinstance(account, str):
                if account not in ROLE_TYPES:
                    raise RecordFieldInvalid("entries", "accounting.role_unknown")
                if account not in roles:
                    raise AccountRoleUnmapped(account)
                account = roles[account].account_id
            resolved.append(Entry(account, line.debit, line.credit, line.description))
        ids = {line.account for line in resolved if isinstance(line.account, UUID)}
        accounts = await find_accounts(self.session, company_id, ids)
        if ids - accounts.keys():
            raise RecordReferenceInvalid()
        for found in accounts.values():
            ensure_postable(found, "entries")
        return resolved

    async def _write(self, journal: Journal, timezone: str, lines: Sequence[Entry]) -> Journal:
        """Draft + baris, baru nomor (paling akhir agar counter ditahan sesingkat mungkin), lalu
        satu UPDATE yang memposting (disyaratkan trigger)."""
        tenant_id = await ensure_tenant_bound(self.session)
        journal.tenant_id = tenant_id
        self.session.add(journal)
        await self.session.flush()
        for position, line in enumerate(lines, start=1):
            self.session.add(
                JournalLine(
                    tenant_id=tenant_id,
                    company_id=journal.company_id,
                    journal_id=journal.id,
                    position=position,
                    account_id=line.account,
                    debit=line.debit,
                    credit=line.credit,
                    description=line.description,
                )
            )
        await self.session.flush()
        await self._number(journal, timezone)
        return journal

    async def _number(self, journal: Journal, timezone: str) -> None:
        """Nomor dari seri, lalu satu UPDATE yang memposting."""
        # Siang hari di zona perusahaan: periode seri mengikuti tanggal jurnal, bukan hari ini.
        at = datetime.combine(journal.entry_date, time(12), ZoneInfo(timezone))
        try:
            number = await NumberingService(self.session).next_number(
                DOC_TYPE, journal.company_id, at=at
            )
        except SeriesUnavailable as exc:
            raise JournalSeriesMissing(DOC_TYPE) from exc
        journal.status, journal.number = "posted", number
        journal.posted_at, journal.posted_by = datetime.now(UTC), current_user_id()
        await self.session.flush()

    async def _locked(self, journal_id: UUID) -> Journal:
        """Dikunci sampai transaksi selesai, supaya dua pembalikan tidak berjalan bersamaan."""
        tenant_id = await ensure_tenant_bound(self.session)
        await prepare_quota_lock(self.session, "journal lock")
        stmt = (
            sa.select(Journal)
            .where(
                Journal.tenant_id == tenant_id,
                Journal.id == journal_id,
                Journal.deleted_at.is_(None),
            )
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        journal = (await self.session.scalars(stmt)).one_or_none()
        if journal is None:
            raise RecordNotFound()
        return journal

    async def _is_reversed(self, original: Journal) -> bool:
        found = sa.exists().where(
            Journal.tenant_id == original.tenant_id,
            Journal.reversal_of_id == original.id,
            Journal.deleted_at.is_(None),
        )
        return bool(await self.session.scalar(sa.select(found)))

    async def _lines(self, journal: Journal) -> Sequence[JournalLine]:
        stmt = (
            sa.select(JournalLine)
            .where(
                JournalLine.tenant_id == journal.tenant_id,
                JournalLine.journal_id == journal.id,
                JournalLine.deleted_at.is_(None),
            )
            .order_by(JournalLine.position, JournalLine.id)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(stmt)).all()
