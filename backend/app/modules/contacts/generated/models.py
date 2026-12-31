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
    __detail_children__ = (
        "contacts_addresses",
        "contacts_persons",
    )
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
            "payment_term_id",
            "approval_status",
        ),
        fields={
            "company_id": FieldUI(ref="org.company"),
            "category_id": FieldUI(ref="contacts.category"),
            "branch_id": FieldUI(ref="org.branch"),
            "payment_term_id": FieldUI(ref="contacts.payment_term"),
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
        tenant_fk("contacts_payment_terms", "payment_term_id", ondelete="RESTRICT"),
        Index("ix_contacts_payment_term_id", "tenant_id", "company_id", "payment_term_id"),
        CheckConstraint("kind IN ('customer', 'supplier', 'both')", name="kind"),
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
    payment_term_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    payment_days: Mapped[int | None] = mapped_column(Integer)
    discount: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    since: Mapped[date | None] = mapped_column(Date)
    is_taxable: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    notes: Mapped[str | None] = mapped_column(Text)
    approval_status: Mapped[str] = approval_status_column()
    approval_editors: Mapped[list[UUID]] = approval_editors_column()


class Address(BaseRecord, Base):
    __tablename__ = "contacts_addresses"
    __custom_fields_model__: ClassVar[str] = "contacts.address"
    __recyclable__ = True
    __audit_personal__: ClassVar[frozenset[str]] = frozenset(
        {"name", "line", "city", "postal_code", "phone"}
    )
    __inherits__ = ("contact_id", ("branch_id",))
    __attachment_parent__ = "contacts.address"
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "contacts.address.view",
        "delete": "contacts.address.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id", "branch": "branch_id"}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="contacts.address",
        read_schema=schemas.AddressRead,
        create_schema=schemas.AddressCreate,
        update_schema=schemas.AddressUpdate,
        endpoints=Endpoints(base="/contacts/addresses"),
        title_field="name",
        list_columns=(
            "code",
            "name",
            "contact_id",
            "kind",
            "city",
            "postal_code",
        ),
        searchable=("code", "name"),
        sortable=("code",),
        filterable=(
            "company_id",
            "contact_id",
            "branch_id",
        ),
        fields={
            "company_id": FieldUI(ref="org.company"),
            "contact_id": FieldUI(ref="contacts.contact"),
            "branch_id": FieldUI(ref="org.branch"),
            "line": FieldUI(widget="textarea"),
        },
    )
    __table_args__ = (
        custom_fields_gin("contacts_addresses"),
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "company_id", "id"),
        Index(
            "uq_contacts_addresses_tenant_id_company_id_code",
            "tenant_id",
            "company_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "contact_id"],
            ["contacts.tenant_id", "contacts.company_id", "contacts.id"],
            name="fk_contacts_addresses_contact_id",
            ondelete="RESTRICT",
        ),
        Index("ix_contacts_addresses_contact_id", "tenant_id", "company_id", "contact_id"),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "branch_id"],
            ["branches.tenant_id", "branches.company_id", "branches.id"],
            name="fk_contacts_addresses_branch_id",
            ondelete="RESTRICT",
        ),
        Index("ix_contacts_addresses_branch_id", "tenant_id", "company_id", "branch_id"),
        CheckConstraint("kind IN ('billing', 'shipping', 'other')", name="kind"),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    contact_id: Mapped[UUID] = tenant_fk_column(nullable=False)
    kind: Mapped[str] = mapped_column(String(30))
    line: Mapped[str] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(String(100))
    postal_code: Mapped[str | None] = mapped_column(String(12))
    phone: Mapped[str | None] = mapped_column(String(30))
    is_default: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    branch_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)


class Person(BaseRecord, Base):
    __tablename__ = "contacts_persons"
    __custom_fields_model__: ClassVar[str] = "contacts.person"
    __recyclable__ = True
    __audit_personal__: ClassVar[frozenset[str]] = frozenset({"name", "email", "phone", "notes"})
    __inherits__ = ("contact_id", ("branch_id",))
    __attachment_parent__ = "contacts.person"
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "contacts.person.view",
        "delete": "contacts.person.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id", "branch": "branch_id"}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="contacts.person",
        read_schema=schemas.PersonRead,
        create_schema=schemas.PersonCreate,
        update_schema=schemas.PersonUpdate,
        endpoints=Endpoints(base="/contacts/persons"),
        title_field="name",
        list_columns=(
            "code",
            "name",
            "contact_id",
            "position",
            "email",
            "phone",
        ),
        searchable=("code", "name"),
        sortable=("code",),
        filterable=(
            "company_id",
            "contact_id",
            "branch_id",
        ),
        fields={
            "company_id": FieldUI(ref="org.company"),
            "contact_id": FieldUI(ref="contacts.contact"),
            "branch_id": FieldUI(ref="org.branch"),
            "notes": FieldUI(widget="textarea"),
        },
    )
    __table_args__ = (
        custom_fields_gin("contacts_persons"),
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "company_id", "id"),
        Index(
            "uq_contacts_persons_tenant_id_company_id_code",
            "tenant_id",
            "company_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "contact_id"],
            ["contacts.tenant_id", "contacts.company_id", "contacts.id"],
            name="fk_contacts_persons_contact_id",
            ondelete="RESTRICT",
        ),
        Index("ix_contacts_persons_contact_id", "tenant_id", "company_id", "contact_id"),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "branch_id"],
            ["branches.tenant_id", "branches.company_id", "branches.id"],
            name="fk_contacts_persons_branch_id",
            ondelete="RESTRICT",
        ),
        Index("ix_contacts_persons_branch_id", "tenant_id", "company_id", "branch_id"),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    contact_id: Mapped[UUID] = tenant_fk_column(nullable=False)
    position: Mapped[str | None] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(30))
    notes: Mapped[str | None] = mapped_column(Text)
    branch_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)


class PaymentTerm(BaseRecord, Base):
    __tablename__ = "contacts_payment_terms"
    __custom_fields_model__: ClassVar[str] = "contacts.payment_term"
    __recyclable__ = True
    __attachment_parent__ = "contacts.payment_term"
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "contacts.payment_term.view",
        "delete": "contacts.payment_term.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="contacts.payment_term",
        read_schema=schemas.PaymentTermRead,
        create_schema=schemas.PaymentTermCreate,
        update_schema=schemas.PaymentTermUpdate,
        endpoints=Endpoints(base="/contacts/payment-terms"),
        title_field="name",
        list_columns=(
            "code",
            "name",
            "days",
        ),
        searchable=("code", "name"),
        sortable=("code",),
        filterable=(),
        fields={"description": FieldUI(widget="textarea")},
    )
    __table_args__ = (
        custom_fields_gin("contacts_payment_terms"),
        Index(
            "uq_contacts_payment_terms_tenant_id_code",
            "tenant_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        CheckConstraint("days >= 0", name="days"),
    )

    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    days: Mapped[int] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
