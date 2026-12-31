# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.framework.resource_schemas import (
    CleanInput,
    CustomFieldsIn,
    ListPage,
    PatchInput,
    RecordRead,
)


class AccountCreate(CleanInput):
    company_id: UUID
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    account_type: Literal[
        "cash_bank",
        "receivable",
        "inventory",
        "other_current_asset",
        "fixed_asset",
        "other_asset",
        "payable",
        "other_current_liability",
        "long_term_liability",
        "equity",
        "revenue",
        "cost_of_sales",
        "expense",
        "other_income",
        "other_expense",
    ]
    parent_id: UUID | None = None
    is_group: bool = False
    is_inactive: bool = False
    description: str | None = Field(default=None, max_length=1000)
    custom_fields: CustomFieldsIn = Field(default_factory=dict)


class AccountUpdate(PatchInput):
    nullable = frozenset(
        (
            "parent_id",
            "description",
        )
    )

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    account_type: (
        Literal[
            "cash_bank",
            "receivable",
            "inventory",
            "other_current_asset",
            "fixed_asset",
            "other_asset",
            "payable",
            "other_current_liability",
            "long_term_liability",
            "equity",
            "revenue",
            "cost_of_sales",
            "expense",
            "other_income",
            "other_expense",
        ]
        | None
    ) = None
    parent_id: UUID | None = None
    is_group: bool | None = None
    is_inactive: bool | None = None
    description: str | None = Field(default=None, max_length=1000)
    custom_fields: CustomFieldsIn | None = None


class AccountRead(RecordRead):
    company_id: UUID
    code: str
    name: str
    account_type: str
    parent_id: UUID | None
    parent_id_label: str | None = None
    is_group: bool
    is_inactive: bool
    description: str | None


class AccountPage(ListPage):
    items: list[AccountRead]
