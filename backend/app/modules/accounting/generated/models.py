# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from typing import ClassVar
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import (
    NOT_DELETED,
    BaseRecord,
    custom_fields_gin,
    tenant_fk,
    tenant_fk_column,
)
from app.framework.ui_meta import Endpoints, FieldUI, ModelUI
from app.modules.accounting.generated import schemas
from app.modules.org import models as _org_models  # noqa: F401


class Account(BaseRecord, Base):
    __tablename__ = "accounting_accounts"
    __custom_fields_model__: ClassVar[str] = "accounting.account"
    __recyclable__ = True
    __attachment_parent__ = "accounting.account"
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "accounting.account.view",
        "delete": "accounting.account.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="accounting.account",
        read_schema=schemas.AccountRead,
        create_schema=schemas.AccountCreate,
        update_schema=schemas.AccountUpdate,
        endpoints=Endpoints(base="/accounting/accounts"),
        title_field="name",
        list_columns=(
            "code",
            "name",
            "account_type",
            "parent_id",
            "is_group",
            "is_inactive",
        ),
        searchable=("code", "name"),
        sortable=("code",),
        filterable=(
            "company_id",
            "parent_id",
        ),
        fields={
            "company_id": FieldUI(ref="org.company"),
            "parent_id": FieldUI(ref="accounting.account"),
            "description": FieldUI(widget="textarea"),
        },
    )
    __table_args__ = (
        custom_fields_gin("accounting_accounts"),
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "company_id", "id"),
        Index(
            "uq_accounting_accounts_tenant_id_company_id_code",
            "tenant_id",
            "company_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "parent_id"],
            [
                "accounting_accounts.tenant_id",
                "accounting_accounts.company_id",
                "accounting_accounts.id",
            ],
            name="fk_accounting_accounts_parent_id",
            ondelete="RESTRICT",
        ),
        Index("ix_accounting_accounts_parent_id", "tenant_id", "company_id", "parent_id"),
        CheckConstraint(
            "account_type IN ('cash_bank', 'receivable', 'inventory', 'other_current_asset', "
            "'fixed_asset', 'other_asset', 'payable', 'other_current_liability', "
            "'long_term_liability', 'equity', 'revenue', 'cost_of_sales', 'expense', "
            "'other_income', 'other_expense')",
            name="account_type",
        ),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    account_type: Mapped[str] = mapped_column(String(30))
    parent_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    is_group: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_inactive: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    description: Mapped[str | None] = mapped_column(Text)
