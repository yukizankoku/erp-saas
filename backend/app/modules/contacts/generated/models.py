# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from datetime import date
from decimal import Decimal
from typing import ClassVar
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.approval import ApprovalSpec, approval_editors_column, approval_status_column
from app.framework.record import (
    NOT_DELETED,
    BaseRecord,
    custom_fields_gin,
    tenant_fk,
    tenant_fk_column,
)
from app.framework.ui_meta import Endpoints, FieldUI, ModelUI
from app.modules.contacts.generated import schemas
from app.modules.org import models as _org_models  # noqa: F401


class Category(BaseRecord, Base):
    __tablename__ = "contacts_categories"
    __custom_fields_model__: ClassVar[str] = "contacts.category"
    __recyclable__ = True
    __attachment_parent__ = "contacts.category"
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "contacts.category.view",
        "delete": "contacts.category.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="contacts.category",
        read_schema=schemas.CategoryRead,
        create_schema=schemas.CategoryCreate,
        update_schema=schemas.CategoryUpdate,
        endpoints=Endpoints(base="/contacts/categories"),
        title_field="name",
        list_columns=(
            "code",
            "name",
        ),
        searchable=("code", "name"),
        sortable=("code",),
        filterable=(),
        fields={"description": FieldUI(widget="textarea")},
    )
    __table_args__ = (
        custom_fields_gin("contacts_categories"),
        Index(
            "uq_contacts_categories_tenant_id_code",
            "tenant_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
    )

    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)


class Contact(BaseRecord, Base):
    __tablename__ = "contacts"
    __custom_fields_model__: ClassVar[str] = "contacts.contact"
    __recyclable__ = True
    __numbered__ = True
    __approval__ = ApprovalSpec(
        document_type="contacts.contact",
        context={"amount": "credit_limit", "branch_id": "branch_id"},
        link="/contacts/contacts?id={id}",
        label_column="code",
        names=("Kontak", "Contact"),
    )
    __audit_personal__: ClassVar[frozenset[str]] = frozenset({"email", "phone", "address", "notes"})
    __attachment_parent__ = "contacts.contact"
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "contacts.contact.view",
        "delete": "contacts.contact.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id", "branch": "branch_id"}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="contacts.contact",
        read_schema=schemas.ContactRead,
        create_schema=schemas.ContactCreate,
        update_schema=schemas.ContactUpdate,
        endpoints=Endpoints(base="/contacts/contacts"),
        title_field="name",
        list_columns=(
            "code",
            "name",
            "kind",
            "category_id",
            "branch_id",
            "email",
            "approval_status",
        ),
        searchable=("code", "name"),
        sortable=("code",),
        filterable=(
            "company_id",
            "category_id",
            "branch_id",
            "approval_status",
        ),
        fields={
            "company_id": FieldUI(ref="org.company"),
            "category_id": FieldUI(ref="contacts.category"),
            "branch_id": FieldUI(ref="org.branch"),
            "address": FieldUI(widget="textarea"),
            "notes": FieldUI(widget="textarea"),
            "credit_limit": FieldUI(type="money"),
        },
    )
    __table_args__ = (
        custom_fields_gin("contacts"),
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "company_id", "id"),
        Index(
            "uq_contacts_tenant_id_company_id_code",
            "tenant_id",
            "company_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        tenant_fk("contacts_categories", "category_id", ondelete="RESTRICT"),
        Index("ix_contacts_category_id", "tenant_id", "company_id", "category_id"),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "branch_id"],
            ["branches.tenant_id", "branches.company_id", "branches.id"],
            name="fk_contacts_branch_id",
            ondelete="RESTRICT",
        ),
        Index("ix_contacts_branch_id", "tenant_id", "company_id", "branch_id"),
        CheckConstraint("kind IN ('customer', 'supplier')", name="kind"),
        Index("ix_contacts_approval_status", "tenant_id", "company_id", "approval_status"),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    code: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(30))
    category_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    branch_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(30))
    address: Mapped[str | None] = mapped_column(Text)
    credit_limit: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    payment_days: Mapped[int | None] = mapped_column(Integer)
    discount: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    since: Mapped[date | None] = mapped_column(Date)
    is_taxable: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    notes: Mapped[str | None] = mapped_column(Text)
    approval_status: Mapped[str] = approval_status_column()
    approval_editors: Mapped[list[UUID]] = approval_editors_column()
