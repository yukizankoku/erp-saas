"""Aturan bisnis products.product: stok dicatat dalam satuan dasar (ADR 0023 §3)."""

from collections.abc import Mapping
from typing import Any

from app.framework.resource import ResourceService
from app.modules.products.generated.models import Product
from app.modules.products.generated.repositories import ProductRepository
from app.modules.products.generated.schemas import ProductCreate, ProductUpdate
from app.modules.products.unit_service import ensure_base_unit


class ProductService(ResourceService[Product, ProductCreate, ProductUpdate]):
    repository = ProductRepository

    async def validate(self, values: Mapping[str, Any], record: Product | None) -> None:
        unit_id = values.get("unit_id")
        if unit_id is not None and (record is None or unit_id != record.unit_id):
            await ensure_base_unit(self.session, unit_id, "unit_id")
