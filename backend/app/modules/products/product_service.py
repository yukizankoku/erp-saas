"""Aturan bisnis products.product: stok dicatat dalam satuan dasar (ADR 0023 §3)."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordFieldInvalid
from app.framework.resource import ResourceService
from app.modules.products.generated.models import Product, ProductUnit
from app.modules.products.generated.repositories import ProductRepository
from app.modules.products.generated.schemas import ProductCreate, ProductUpdate
from app.modules.products.unit_service import ensure_base_unit


class ProductService(ResourceService[Product, ProductCreate, ProductUpdate]):
    repository = ProductRepository

    async def validate(self, values: Mapping[str, Any], record: Product | None) -> None:
        unit_id = values.get("unit_id")
        if unit_id is None or (record is not None and unit_id == record.unit_id):
            return
        if record is not None:
            await self._ensure_no_product_units(record.id)
        await ensure_base_unit(self.session, unit_id, "unit_id")

    async def _ensure_no_product_units(self, product_id: UUID) -> None:
        """Isi satuan produk dihitung terhadap satuan stok, jadi satuan stok tidak diganti selama
        barisnya ada (seluruh tenant, termasuk Recycle Bin). Produk dikunci dulu (urutan: produk →
        satuan, lihat `UnitService`): penulis satuan produk yang sedang berjalan ditunggu."""
        await self.records.locked(product_id)
        tenant_id = await ensure_tenant_bound(self.session)
        used = sa.exists().where(
            ProductUnit.tenant_id == tenant_id, ProductUnit.product_id == product_id
        )
        if await self.session.scalar(sa.select(used)):
            raise RecordFieldInvalid("unit_id", "products.unit_has_product_units")
