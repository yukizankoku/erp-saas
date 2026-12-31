"""Schema rute tambahan modul akuntansi (yang lain dihasilkan generator)."""

import unicodedata
from datetime import date
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, StringConstraints

from app.core.plain_name import NO_NAME, plain_name
from app.framework.resource_schemas import CleanInput
from app.modules.accounting.account_templates import TemplateKey
from app.modules.accounting.models import REASON_MAX


class TemplateInstall(CleanInput):
    company_id: UUID
    template: TemplateKey


class TemplateInstalled(BaseModel):
    created: int


def _readable(reason: str) -> str:
    """Alasan masuk log audit yang tidak bisa diperbaiki, jadi harus terbaca apa adanya: ada huruf
    atau angka, tanpa karakter tersembunyi atau pembalik arah teks."""
    if any(unicodedata.category(c) in ("Cc", "Cf") and c not in "\r\n\t" for c in reason):
        raise ValueError("must not contain control or invisible characters")
    if plain_name(reason) == NO_NAME:
        raise ValueError("needs at least one letter or digit")
    return reason


class PeriodsRead(BaseModel):
    company_id: UUID
    locked_until: date | None
    closable_until: date
    fiscal_year_start_month: int
    can_close: bool
    can_reopen: bool


class PeriodClose(CleanInput):
    """Tutup semua tanggal sampai `until` (akhir bulan). `expected` = kunci yang sedang tampil."""

    company_id: UUID
    until: date
    expected: date | None


class PeriodReopen(CleanInput):
    """Sisakan kunci sampai `until`; `null` = semua periode terbuka lagi."""

    company_id: UUID
    until: date | None
    expected: date
    reason: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=REASON_MAX),
        AfterValidator(_readable),
    ]
