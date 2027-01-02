"""Model khusus test integrasi (metadata terpisah dari `app.core.db.Base`)."""

from datetime import date
from decimal import Decimal
from typing import ClassVar
from uuid import UUID

from sqlalchemy import CheckConstraint, Date, Index, Integer, MetaData, Numeric, String, Uuid, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.db import NAMING_CONVENTION
from app.framework.approval import (
    ApprovalSpec,
    approval_editors_column,
    approval_status_column,
)
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column
from app.framework.repository import TenantRepository
from app.framework.resource import ResourceRepository


class IntegrationBase(DeclarativeBase):
    # Metadata sendiri: tabel uji tidak ikut autogenerate / `alembic check`.
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Item(BaseRecord, IntegrationBase):
    __tablename__ = "rls_test_items"
    __custom_fields_model__ = "test.item"  # hanya agar repository menerima isian (ADR 0014 §8)
    __table_args__ = (
        Index("ix_rls_test_items_tenant_id_name", "tenant_id", "name"),
        Index(
            "uq_rls_test_items_tenant_id_code",
            "tenant_id",
            "code",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(String(100))
    code: Mapped[str | None] = mapped_column(String(50))


class ItemChild(BaseRecord, IntegrationBase):
    """Anak `Item` untuk menguji lazy/selectin load lintas tenant."""

    __tablename__ = "rls_test_item_children"
    __table_args__ = (
        tenant_fk("rls_test_items", "item_id"),
        Index("ix_rls_test_item_children_tenant_id_item_id", "tenant_id", "item_id"),
    )

    item_id: Mapped[UUID] = tenant_fk_column()
    label: Mapped[str] = mapped_column(String(100))


Item.children = relationship(ItemChild, lazy="select")  # type: ignore[attr-defined]


class ItemRepository(TenantRepository[Item]):
    model = Item


class AuditProbe(BaseRecord, IntegrationBase):
    """Model uji audit: kolom sensitif, `status`, kolom dikecualikan & diredaksi per model."""

    __tablename__ = "rls_test_audit_probes"
    __custom_fields_model__ = "test.audit_probe"
    __table_args__ = (Index("ix_rls_test_audit_probes_tenant_id_name", "tenant_id", "name"),)
    __audit_exclude__ = frozenset({"internal_note"})
    __audit_redact__ = frozenset({"memo"})

    name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), server_default=text("'draft'"))
    password_hash: Mapped[str | None] = mapped_column(String(200))
    api_token: Mapped[str | None] = mapped_column(String(200))
    memo: Mapped[str | None] = mapped_column(String(200))
    internal_note: Mapped[str | None] = mapped_column(String(200))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    due_on: Mapped[date | None] = mapped_column(Date)


class AuditProbeRepository(TenantRepository[AuditProbe]):
    model = AuditProbe


class RecycleDoc(BaseRecord, IntegrationBase):
    """Induk Recycle Bin: kode unik parsial, status terposting, anak `RecycleLine`."""

    __tablename__ = "rls_test_recycle_docs"
    __recyclable__ = True
    __table_args__ = (
        Index(
            "uq_rls_test_recycle_docs_tenant_id_code",
            "tenant_id",
            "code",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )
    __recycle_children__ = ("rls_test_recycle_lines",)
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "org.company.view",
        "delete": "org.company.delete",
    }
    __recycle_search__ = ("code", "title")
    __posted_statuses__ = frozenset({"posted"})

    code: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(100), server_default=text("''"))
    status: Mapped[str] = mapped_column(String(20), server_default=text("'draft'"))


class RecycleLine(BaseRecord, IntegrationBase):
    __tablename__ = "rls_test_recycle_lines"
    __recyclable__ = True
    __table_args__ = (
        tenant_fk("rls_test_recycle_docs", "doc_id", ondelete="RESTRICT"),
        Index("ix_rls_test_recycle_lines_tenant_id_doc_id", "tenant_id", "doc_id"),
    )

    doc_id: Mapped[UUID] = tenant_fk_column()
    label: Mapped[str] = mapped_column(String(100))


class LegalDoc(BaseRecord, IntegrationBase):
    """Dikecualikan dari purge (retensi legal)."""

    __tablename__ = "rls_test_legal_docs"
    __recyclable__ = True
    __table_args__ = (Index("ix_rls_test_legal_docs_tenant_id_name", "tenant_id", "name"),)
    __purge_exempt__ = True

    name: Mapped[str] = mapped_column(String(100))


class LockedNote(BaseRecord, IntegrationBase):
    """Tabel tanpa hak DELETE bagi role aplikasi (seperti `attachments`): purge ditolak."""

    __tablename__ = "rls_test_locked_notes"
    __recyclable__ = True
    __table_args__ = (Index("ix_rls_test_locked_notes_tenant_id_name", "tenant_id", "name"),)

    name: Mapped[str] = mapped_column(String(100))


class RecycleDocRepository(TenantRepository[RecycleDoc]):
    model = RecycleDoc


class RecycleLineRepository(TenantRepository[RecycleLine]):
    model = RecycleLine


class LegalDocRepository(TenantRepository[LegalDoc]):
    model = LegalDoc


class LockedNoteRepository(TenantRepository[LockedNote]):
    model = LockedNote


DOC_VIEW = "core.audit.view"  # izin terdaftar mana pun; model uji tidak punya menu sendiri


class ApprovalDoc(BaseRecord, IntegrationBase):
    """Dokumen uji ber-`__approval__` (PO-like): nominal, cabang, departemen, company."""

    __tablename__ = "rls_test_approval_docs"
    __table_args__ = (Index("ix_rls_test_approval_docs_tenant_id_number", "tenant_id", "number"),)
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id", "branch": "branch_id"}
    __approval__ = ApprovalSpec(
        document_type="test.approval_doc",
        context={
            "amount": "total_amount",
            "branch_id": "branch_id",
            "department_id": "department_id",
        },
        link="/test/approval-docs/{id}",
        label_column="number",
        view_permission=DOC_VIEW,
    )

    number: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(100), server_default=text("''"))
    company_id: Mapped[UUID | None] = mapped_column(Uuid)
    branch_id: Mapped[UUID | None] = mapped_column(Uuid)
    department_id: Mapped[UUID | None] = mapped_column(Uuid)
    total_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    approval_status: Mapped[str] = approval_status_column()
    approval_editors: Mapped[list[UUID]] = approval_editors_column()


class ApprovalDocRepository(TenantRepository[ApprovalDoc]):
    model = ApprovalDoc


class ApprovalDocB(BaseRecord, IntegrationBase):
    """Jenis dokumen kedua ber-`__approval__` (uji filter inbox lintas jenis)."""

    __tablename__ = "rls_test_approval_docs_b"
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __approval__ = ApprovalSpec(
        document_type="test.approval_doc_b",
        context={"amount": "total_amount"},
        label_column="number",
    )

    number: Mapped[str] = mapped_column(String(50))
    company_id: Mapped[UUID | None] = mapped_column(Uuid)
    total_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    approval_status: Mapped[str] = approval_status_column()
    approval_editors: Mapped[list[UUID]] = approval_editors_column()


class ApprovalDocBRepository(TenantRepository[ApprovalDocB]):
    model = ApprovalDocB


class Bill(BaseRecord, IntegrationBase):
    """Dokumen berbaris (#341): bisa diajukan dan diposting; `BillLine` dan `BillTax` isinya."""

    __tablename__ = "rls_test_bills"
    __recyclable__ = True
    __table_args__ = (Index("ix_rls_test_bills_tenant_id_code", "tenant_id", "code"),)
    __recycle_children__ = ("rls_test_bill_lines",)
    __posted_statuses__ = frozenset({"posted", "reversed"})
    __approval__ = ApprovalSpec(document_type="test.bill", view_permission=DOC_VIEW)

    code: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20), server_default=text("'draft'"))
    reversed_by_id: Mapped[UUID | None] = mapped_column(Uuid)
    company_id: Mapped[UUID | None] = mapped_column(Uuid)
    approval_status: Mapped[str] = approval_status_column()
    approval_editors: Mapped[list[UUID]] = approval_editors_column()


class BillLine(BaseRecord, IntegrationBase):
    __tablename__ = "rls_test_bill_lines"
    __recyclable__ = True
    __custom_fields_model__ = "test.bill_line"
    __table_args__ = (
        tenant_fk("rls_test_bills", "bill_id"),
        Index("ix_rls_test_bill_lines_tenant_id_bill_id", "tenant_id", "bill_id"),
    )
    __recycle_children__ = ("rls_test_bill_taxes",)

    bill_id: Mapped[UUID] = tenant_fk_column()
    label: Mapped[str] = mapped_column(String(100))


class BillTax(BaseRecord, IntegrationBase):
    """Baris dari baris: dokumennya dicari lewat `BillLine`."""

    __tablename__ = "rls_test_bill_taxes"
    __recyclable__ = True
    __table_args__ = (
        tenant_fk("rls_test_bill_lines", "line_id"),
        Index("ix_rls_test_bill_taxes_tenant_id_line_id", "tenant_id", "line_id"),
    )

    line_id: Mapped[UUID] = tenant_fk_column()
    label: Mapped[str] = mapped_column(String(100))


class BillRepository(TenantRepository[Bill]):
    model = Bill


class BillLineRepository(ResourceRepository[BillLine]):
    model = BillLine


class Part(BaseRecord, IntegrationBase):
    """Data yang dirujuk baris dokumen uji (ADR 0024)."""

    __tablename__ = "rls_test_parts"
    __custom_fields_model__ = "test.part"
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __table_args__ = (Index("ix_rls_test_parts_tenant_id_code", "tenant_id", "code"),)

    company_id: Mapped[UUID] = mapped_column(Uuid)
    code: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(100))


class Order(BaseRecord, IntegrationBase):
    """Dokumen bernomor dengan `lines`; `__ui__`-nya dipasang test (tidak ikut katalog aplikasi)."""

    __tablename__ = "rls_test_orders"
    __custom_fields_model__ = "test.order"
    __recyclable__ = True
    __numbered__ = True
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __recycle_children__ = ("rls_test_order_lines",)
    __posted_statuses__ = frozenset({"posted"})
    __approval__ = ApprovalSpec(document_type="test.order", view_permission=DOC_VIEW)
    __table_args__ = (Index("ix_rls_test_orders_tenant_id_code", "tenant_id", "code"),)

    company_id: Mapped[UUID] = mapped_column(Uuid)
    code: Mapped[str] = mapped_column(String(50))
    note: Mapped[str] = mapped_column(String(100), server_default=text("''"))
    total: Mapped[Decimal] = mapped_column(Numeric(20, 4), server_default=text("0"))
    status: Mapped[str] = mapped_column(String(20), server_default=text("'draft'"))
    approval_status: Mapped[str] = approval_status_column()
    approval_editors: Mapped[list[UUID]] = approval_editors_column()


class OrderLine(BaseRecord, IntegrationBase):
    __tablename__ = "rls_test_order_lines"
    __recyclable__ = True
    __table_args__ = (
        tenant_fk("rls_test_orders", "order_id"),
        tenant_fk("rls_test_parts", "part_id"),
        # Galat database di tengah flush (sesudah nomor diambil).
        CheckConstraint("quantity < 1000000", name="quantity_limit"),
        Index("ix_rls_test_order_lines_tenant_id_order_id", "tenant_id", "order_id", "position"),
    )

    company_id: Mapped[UUID] = mapped_column(Uuid)
    order_id: Mapped[UUID] = tenant_fk_column()
    position: Mapped[int] = mapped_column(Integer)
    part_id: Mapped[UUID] = tenant_fk_column()
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 6))
    note: Mapped[str] = mapped_column(String(100), server_default=text("''"))
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 4), server_default=text("0"))
