"""Schema API jurnal manual dan pemetaan peran akun (ACC-02/ACC-03, ADR 0024).

Asal, status, nomor, dan kolom pembalikan hanya ada di schema baca: klien tidak bisa mengisinya."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, ClassVar
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from app.framework.resource_schemas import (
    CleanInput,
    DecimalIn,
    DecimalStr,
    ListPage,
    PatchInput,
    RecordRead,
)
from app.framework.ui_meta import MAX_LINES
from app.modules.accounting.schemas import readable

Amount = Annotated[DecimalIn, Field(ge=0, max_digits=20, decimal_places=4)]
Description = Annotated[str, Field(max_length=500)]
Memo = Annotated[str, Field(max_length=1000)]
EntryDate = Annotated[date, Field(ge=date(1900, 1, 1), le=date(9999, 12, 31))]


class JournalLineIn(CleanInput):
    id: UUID | None = None
    account_id: UUID
    debit: Amount = Decimal(0)
    credit: Amount = Decimal(0)
    description: Description | None = None


class JournalLineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    account_id: UUID
    account_id_label: str | None = None
    debit: DecimalStr
    credit: DecimalStr
    description: str | None


class JournalRead(RecordRead):
    company_id: UUID
    number: str | None
    entry_date: date
    status: str
    memo: str | None
    source_type: str | None
    source_id: UUID | None
    source_event: str | None
    reversal_of_id: UUID | None
    posted_at: datetime | None
    posted_by: UUID | None


class JournalDetail(JournalRead):
    reversed_by_id: UUID | None = None  # jurnal baliknya, bila ada
    lines: list[JournalLineRead] = Field(default_factory=list)


class JournalPage(ListPage):
    items: list[JournalRead]


class JournalCreate(CleanInput):
    company_id: UUID
    entry_date: EntryDate
    memo: Memo | None = None
    lines: list[JournalLineIn] = Field(default_factory=list, max_length=MAX_LINES)


class JournalUpdate(PatchInput):
    """`lines` = keadaan akhir lengkap; tidak dikirim = tidak berubah."""

    nullable: ClassVar[frozenset[str]] = frozenset({"memo"})

    entry_date: EntryDate | None = None
    memo: Memo | None = None
    lines: list[JournalLineIn] | None = Field(default=None, max_length=MAX_LINES)


class JournalReverse(CleanInput):
    """`reason` menjadi keterangan jurnal balik dan tercatat di log audit."""

    on: EntryDate
    reason: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
        AfterValidator(readable),
    ]


class AccountRoleRead(BaseModel):
    role: str
    account_id: UUID | None
    account_label: str | None
    account_types: list[str]  # jenis akun yang boleh dipetakan


class AccountRolesRead(BaseModel):
    company_id: UUID
    items: list[AccountRoleRead]


class AccountRoleSet(CleanInput):
    company_id: UUID
    account_id: UUID
