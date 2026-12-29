# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.framework.resource_schemas import (
    CleanInput,
    CustomFieldsIn,
    DecimalIn,
    DecimalStr,
    ListPage,
    PatchInput,
    RecordRead,
)


class CategoryCreate(CleanInput):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class CategoryUpdate(PatchInput):
    nullable = frozenset(("description",))

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    custom_fields: CustomFieldsIn | None = None


class CategoryRead(RecordRead):
    code: str
    name: str
    description: str | None


class CategoryPage(ListPage):
    items: list[CategoryRead]


class ContactCreate(CleanInput):
    company_id: UUID
    code: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["customer", "supplier"]
    category_id: UUID | None = None
    branch_id: UUID | None = None
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = Field(default=None, max_length=1000)
    credit_limit: DecimalIn | None = Field(default=None, max_digits=20, decimal_places=4)
    payment_days: int | None = Field(default=None, ge=-2147483648, le=2147483647)
    discount: DecimalIn | None = Field(default=None, max_digits=20, decimal_places=10)
    since: date | None = None
    is_taxable: bool = False
    notes: str | None = Field(default=None, max_length=2000)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class ContactUpdate(PatchInput):
    nullable = frozenset(
        (
            "category_id",
            "branch_id",
            "email",
            "phone",
            "address",
            "credit_limit",
            "payment_days",
            "discount",
            "since",
            "notes",
        )
    )

    code: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    kind: Literal["customer", "supplier"] | None = None
    category_id: UUID | None = None
    branch_id: UUID | None = None
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = Field(default=None, max_length=1000)
    credit_limit: DecimalIn | None = Field(default=None, max_digits=20, decimal_places=4)
    payment_days: int | None = Field(default=None, ge=-2147483648, le=2147483647)
    discount: DecimalIn | None = Field(default=None, max_digits=20, decimal_places=10)
    since: date | None = None
    is_taxable: bool | None = None
    notes: str | None = Field(default=None, max_length=2000)
    custom_fields: CustomFieldsIn | None = None


class ContactRead(RecordRead):
    company_id: UUID
    code: str
    name: str
    kind: str
    category_id: UUID | None
    category_id_label: str | None = None
    branch_id: UUID | None
    branch_id_label: str | None = None
    email: str | None
    phone: str | None
    address: str | None
    credit_limit: DecimalStr | None
    payment_days: int | None
    discount: DecimalStr | None
    since: date | None
    is_taxable: bool
    notes: str | None
    approval_status: str


class ContactPage(ListPage):
    items: list[ContactRead]
