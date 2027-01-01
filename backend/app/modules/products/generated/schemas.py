# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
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


class ProductCreate(CleanInput):
    company_id: UUID
    code: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["stock", "consumable", "service"]
    unit_id: UUID
    category_id: UUID | None = None
    barcode: str | None = Field(default=None, min_length=1, max_length=64)
    sale_price: DecimalIn | None = Field(default=None, ge=0, max_digits=20, decimal_places=4)
    is_discontinued: bool = False
    description: str | None = Field(default=None, max_length=2000)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class ProductUpdate(PatchInput):
    nullable = frozenset(
        (
            "category_id",
            "barcode",
            "sale_price",
            "description",
        )
    )

    code: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    kind: Literal["stock", "consumable", "service"] | None = None
    unit_id: UUID | None = None
    category_id: UUID | None = None
    barcode: str | None = Field(default=None, min_length=1, max_length=64)
    sale_price: DecimalIn | None = Field(default=None, ge=0, max_digits=20, decimal_places=4)
    is_discontinued: bool | None = None
    description: str | None = Field(default=None, max_length=2000)
    custom_fields: CustomFieldsIn | None = None


class ProductRead(RecordRead):
    company_id: UUID
    code: str
    name: str
    kind: str
    unit_id: UUID
    unit_id_label: str | None = None
    category_id: UUID | None
    category_id_label: str | None = None
    barcode: str | None
    sale_price: DecimalStr | None
    is_discontinued: bool
    description: str | None


class ProductPage(ListPage):
    items: list[ProductRead]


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


class UnitCreate(CleanInput):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    base_unit_id: UUID | None = None
    factor: DecimalIn | None = Field(default=None, gt=0, max_digits=20, decimal_places=10)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class UnitUpdate(PatchInput):
    nullable = frozenset(
        (
            "base_unit_id",
            "factor",
        )
    )

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    base_unit_id: UUID | None = None
    factor: DecimalIn | None = Field(default=None, gt=0, max_digits=20, decimal_places=10)
    custom_fields: CustomFieldsIn | None = None


class UnitRead(RecordRead):
    code: str
    name: str
    base_unit_id: UUID | None
    base_unit_id_label: str | None = None
    factor: DecimalStr | None


class UnitPage(ListPage):
    items: list[UnitRead]


class ProductUnitCreate(CleanInput):
    company_id: UUID
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    product_id: UUID
    unit_id: UUID
    factor: DecimalIn = Field(gt=0, max_digits=20, decimal_places=10)
    barcode: str | None = Field(default=None, min_length=1, max_length=64)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class ProductUnitUpdate(PatchInput):
    nullable = frozenset(("barcode",))

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    unit_id: UUID | None = None
    factor: DecimalIn | None = Field(default=None, gt=0, max_digits=20, decimal_places=10)
    barcode: str | None = Field(default=None, min_length=1, max_length=64)
    custom_fields: CustomFieldsIn | None = None


class ProductUnitRead(RecordRead):
    company_id: UUID
    code: str
    name: str
    product_id: UUID
    product_id_label: str | None = None
    unit_id: UUID
    unit_id_label: str | None = None
    factor: DecimalStr
    barcode: str | None


class ProductUnitPage(ListPage):
    items: list[ProductUnitRead]
