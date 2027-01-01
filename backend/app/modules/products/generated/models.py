# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from decimal import Decimal
from typing import ClassVar
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Numeric,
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
from app.modules.org import models as _org_models  # noqa: F401
from app.modules.products.generated import schemas


class Product(BaseRecord, Base):
    __tablename__ = "products"
    __custom_fields_model__: ClassVar[str] = "products.product"
    __recyclable__ = True
    __numbered__ = True
    __detail_children__ = ("products_product_units",)
    __attachment_parent__ = "products.product"
    __recycle_search__ = ("code", "name", "barcode")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "products.product.view",
        "delete": "products.product.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="products.product",
        read_schema=schemas.ProductRead,
        create_schema=schemas.ProductCreate,
        update_schema=schemas.ProductUpdate,
        endpoints=Endpoints(base="/products/products"),
        title_field="name",
        list_columns=(
            "code",
            "name",
            "kind",
            "unit_id",
            "category_id",
            "barcode",
        ),
        searchable=("code", "name", "barcode"),
        sortable=("code",),
        filterable=(
            "company_id",
            "unit_id",
            "category_id",
        ),
        fields={
            "company_id": FieldUI(ref="org.company"),
            "unit_id": FieldUI(ref="products.unit"),
            "category_id": FieldUI(ref="products.category"),
            "description": FieldUI(widget="textarea"),
            "sale_price": FieldUI(type="money"),
        },
    )
    __table_args__ = (
        custom_fields_gin("products"),
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "company_id", "id"),
        Index(
            "uq_products_tenant_id_company_id_code",
            "tenant_id",
            "company_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        tenant_fk("products_units", "unit_id", ondelete="RESTRICT"),
        Index("ix_products_unit_id", "tenant_id", "company_id", "unit_id"),
        tenant_fk("products_categories", "category_id", ondelete="RESTRICT"),
        Index("ix_products_category_id", "tenant_id", "company_id", "category_id"),
        CheckConstraint("kind IN ('stock', 'consumable', 'service')", name="kind"),
        Index(
            "uq_products_tenant_id_company_id_barcode",
            "tenant_id",
            "company_id",
            "barcode",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        CheckConstraint("sale_price >= 0", name="sale_price"),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    code: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(30))
    unit_id: Mapped[UUID] = tenant_fk_column(nullable=False)
    category_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    barcode: Mapped[str | None] = mapped_column(String(64))
    sale_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    is_discontinued: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    description: Mapped[str | None] = mapped_column(Text)


class Category(BaseRecord, Base):
    __tablename__ = "products_categories"
    __custom_fields_model__: ClassVar[str] = "products.category"
    __recyclable__ = True
    __attachment_parent__ = "products.category"
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "products.category.view",
        "delete": "products.category.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="products.category",
        read_schema=schemas.CategoryRead,
        create_schema=schemas.CategoryCreate,
        update_schema=schemas.CategoryUpdate,
        endpoints=Endpoints(base="/products/categories"),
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
        custom_fields_gin("products_categories"),
        Index(
            "uq_products_categories_tenant_id_code",
            "tenant_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
    )

    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)


class Unit(BaseRecord, Base):
    __tablename__ = "products_units"
    __custom_fields_model__: ClassVar[str] = "products.unit"
    __recyclable__ = True
    __attachment_parent__ = "products.unit"
    __recycle_search__ = ("code", "name")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "products.unit.view",
        "delete": "products.unit.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="products.unit",
        read_schema=schemas.UnitRead,
        create_schema=schemas.UnitCreate,
        update_schema=schemas.UnitUpdate,
        endpoints=Endpoints(base="/products/units"),
        title_field="name",
        list_columns=(
            "code",
            "name",
            "base_unit_id",
            "factor",
        ),
        searchable=("code", "name"),
        sortable=("code",),
        filterable=("base_unit_id",),
        fields={"base_unit_id": FieldUI(ref="products.unit")},
    )
    __table_args__ = (
        custom_fields_gin("products_units"),
        Index(
            "uq_products_units_tenant_id_code",
            "tenant_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        tenant_fk("products_units", "base_unit_id", ondelete="RESTRICT"),
        Index("ix_products_units_base_unit_id", "tenant_id", "base_unit_id"),
        CheckConstraint("factor > 0", name="factor"),
    )

    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    base_unit_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    factor: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))


class ProductUnit(BaseRecord, Base):
    __tablename__ = "products_product_units"
    __custom_fields_model__: ClassVar[str] = "products.product_unit"
    __recyclable__ = True
    __inherits__ = ("product_id", ())
    __attachment_parent__ = "products.product_unit"
    __recycle_search__ = ("code", "name", "barcode")
    __recycle_permissions__: ClassVar[dict[str, str]] = {
        "view": "products.product_unit.view",
        "delete": "products.product_unit.delete",
    }
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="products.product_unit",
        read_schema=schemas.ProductUnitRead,
        create_schema=schemas.ProductUnitCreate,
        update_schema=schemas.ProductUnitUpdate,
        endpoints=Endpoints(base="/products/product-units"),
        title_field="name",
        list_columns=(
            "code",
            "name",
            "product_id",
            "unit_id",
            "factor",
            "barcode",
        ),
        searchable=("code", "name", "barcode"),
        sortable=("code",),
        filterable=(
            "company_id",
            "product_id",
            "unit_id",
        ),
        fields={
            "company_id": FieldUI(ref="org.company"),
            "product_id": FieldUI(ref="products.product"),
            "unit_id": FieldUI(ref="products.unit"),
        },
    )
    __table_args__ = (
        custom_fields_gin("products_product_units"),
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "company_id", "id"),
        Index(
            "uq_products_product_units_tenant_id_company_id_code",
            "tenant_id",
            "company_id",
            "code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "product_id"],
            ["products.tenant_id", "products.company_id", "products.id"],
            name="fk_products_product_units_product_id",
            ondelete="RESTRICT",
        ),
        Index("ix_products_product_units_product_id", "tenant_id", "company_id", "product_id"),
        tenant_fk("products_units", "unit_id", ondelete="RESTRICT"),
        Index("ix_products_product_units_unit_id", "tenant_id", "company_id", "unit_id"),
        CheckConstraint("factor > 0", name="factor"),
        Index(
            "uq_products_product_units_tenant_id_company_id_barcode",
            "tenant_id",
            "company_id",
            "barcode",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "uq_products_product_units_product_id_unit_id",
            "tenant_id",
            "company_id",
            "product_id",
            "unit_id",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    product_id: Mapped[UUID] = tenant_fk_column(nullable=False)
    unit_id: Mapped[UUID] = tenant_fk_column(nullable=False)
    factor: Mapped[Decimal] = mapped_column(Numeric(20, 10))
    barcode: Mapped[str | None] = mapped_column(String(64))
