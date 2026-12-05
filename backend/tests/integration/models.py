"""Model khusus test integrasi (metadata terpisah dari `app.core.db.Base`)."""

from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Date, Index, MetaData, Numeric, String, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.db import NAMING_CONVENTION
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column
from app.framework.repository import TenantRepository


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
