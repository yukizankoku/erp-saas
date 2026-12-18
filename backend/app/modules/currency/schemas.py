"""Schema Pydantic modul currency (ADR 0016). Kurs/jumlah selalu string desimal, tanpa float.

Input `rate` & `amount` bertipe `str` ber-pola (bukan `Decimal`): body JSON angka (`1.5`) sudah
di-parse sebagai float oleh JSON parser sehingga presisi hilang sebelum validasi — angka JSON
ditolak 422, klien wajib mengirim string (`"16250.5"`). Output `Decimal` diserialisasi sebagai
string (`format(v, "f")`), jadi OpenAPI memberi tipe `string`.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, PlainSerializer, StringConstraints

RateType = Literal["transaction", "tax"]
RateSource = Literal["manual", "import"]

CURRENCY_PATTERN = r"^[A-Za-z]{3}$"
# Kurs NUMERIC(20,10): maks 10 digit bulat, 10 desimal (tanpa eksponen/tanda/whitespace).
RATE_PATTERN = r"^[0-9]{1,10}(\.[0-9]{1,10})?$"
# Jumlah uang NUMERIC(20,4)-ish: tanda opsional, maks 16 digit bulat, 6 desimal.
AMOUNT_PATTERN = r"^-?[0-9]{1,16}(\.[0-9]{1,6})?$"

CurrencyCode = Annotated[str, StringConstraints(pattern=CURRENCY_PATTERN)]
DecimalStr = Annotated[Decimal, PlainSerializer(lambda v: format(v, "f"), return_type=str)]


class CurrencyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    name: str
    minor_unit: int
    active: bool


class RateSet(BaseModel):
    """Body upsert kurs: kunci unik = (company, from, to, rate_type, rate_date)."""

    model_config = ConfigDict(extra="forbid")

    from_currency: CurrencyCode
    to_currency: CurrencyCode
    rate_date: date
    rate: Annotated[str, StringConstraints(pattern=RATE_PATTERN)]
    rate_type: RateType = "transaction"
    company_id: UUID | None = None  # None = kurs tenant-wide
    source: RateSource = "manual"


class RateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    version: int
    company_id: UUID | None
    from_currency: str
    to_currency: str
    rate_type: str
    rate_date: date
    rate: DecimalStr
    source: str
    created_at: datetime
    updated_at: datetime


class RatePage(BaseModel):
    items: list[RateRead]
    page: int
    page_size: int
    has_more: bool


class RateLookup(BaseModel):
    from_currency: str
    to_currency: str
    on_date: date
    rate_type: RateType
    company_id: UUID | None
    rate: DecimalStr
    amount: DecimalStr | None = None
    converted: DecimalStr | None = None
