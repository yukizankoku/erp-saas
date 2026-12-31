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
    kind: Literal["customer", "supplier", "both"]
    category_id: UUID | None = None
    branch_id: UUID | None = None
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = Field(default=None, max_length=1000)
    credit_limit: DecimalIn | None = Field(default=None, max_digits=20, decimal_places=4)
    payment_term_id: UUID | None = None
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
            "payment_term_id",
            "payment_days",
            "discount",
            "since",
            "notes",
        )
    )

    code: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    kind: Literal["customer", "supplier", "both"] | None = None
    category_id: UUID | None = None
    branch_id: UUID | None = None
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = Field(default=None, max_length=1000)
    credit_limit: DecimalIn | None = Field(default=None, max_digits=20, decimal_places=4)
    payment_term_id: UUID | None = None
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
    payment_term_id: UUID | None
    payment_term_id_label: str | None = None
    payment_days: int | None
    discount: DecimalStr | None
    since: date | None
    is_taxable: bool
    notes: str | None
    approval_status: str


class ContactPage(ListPage):
    items: list[ContactRead]


class AddressCreate(CleanInput):
    company_id: UUID
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    contact_id: UUID
    kind: Literal["billing", "shipping", "other"]
    line: str = Field(min_length=1, max_length=1000)
    city: str | None = Field(default=None, max_length=100)
    postal_code: str | None = Field(default=None, max_length=12)
    phone: str | None = Field(default=None, max_length=30)
    is_default: bool = False
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class AddressUpdate(PatchInput):
    nullable = frozenset(
        (
            "city",
            "postal_code",
            "phone",
        )
    )

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    kind: Literal["billing", "shipping", "other"] | None = None
    line: str | None = Field(default=None, min_length=1, max_length=1000)
    city: str | None = Field(default=None, max_length=100)
    postal_code: str | None = Field(default=None, max_length=12)
    phone: str | None = Field(default=None, max_length=30)
    is_default: bool | None = None
    custom_fields: CustomFieldsIn | None = None


class AddressRead(RecordRead):
    company_id: UUID
    code: str
    name: str
    contact_id: UUID
    contact_id_label: str | None = None
    kind: str
    line: str
    city: str | None
    postal_code: str | None
    phone: str | None
    is_default: bool
    branch_id: UUID | None
    branch_id_label: str | None = None


class AddressPage(ListPage):
    items: list[AddressRead]


class PersonCreate(CleanInput):
    company_id: UUID
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    contact_id: UUID
    position: str | None = Field(default=None, max_length=100)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=30)
    notes: str | None = Field(default=None, max_length=2000)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class PersonUpdate(PatchInput):
    nullable = frozenset(
        (
            "position",
            "email",
            "phone",
            "notes",
        )
    )

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    position: str | None = Field(default=None, max_length=100)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=30)
    notes: str | None = Field(default=None, max_length=2000)
    custom_fields: CustomFieldsIn | None = None


class PersonRead(RecordRead):
    company_id: UUID
    code: str
    name: str
    contact_id: UUID
    contact_id_label: str | None = None
    position: str | None
    email: str | None
    phone: str | None
    notes: str | None
    branch_id: UUID | None
    branch_id_label: str | None = None


class PersonPage(ListPage):
    items: list[PersonRead]


class PaymentTermCreate(CleanInput):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    days: int = Field(ge=0, le=2147483647)
    description: str | None = Field(default=None, max_length=1000)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class PaymentTermUpdate(PatchInput):
    nullable = frozenset(("description",))

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    days: int | None = Field(default=None, ge=0, le=2147483647)
    description: str | None = Field(default=None, max_length=1000)
    custom_fields: CustomFieldsIn | None = None


class PaymentTermRead(RecordRead):
    code: str
    name: str
    days: int
    description: str | None


class PaymentTermPage(ListPage):
    items: list[PaymentTermRead]
