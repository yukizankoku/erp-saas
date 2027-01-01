"""Aturan bisnis products.product_unit: satuannya sejenis dengan satuan stok produk (#421)."""

from collections.abc import Mapping
from typing import Any

from app.framework.errors import RecordFieldInvalid, RecordReferenceInvalid
from app.framework.resource import ResourceService
from app.modules.products.generated.models import ProductUnit
from app.modules.products.generated.repositories import ProductRepository, ProductUnitRepository
from app.modules.products.generated.schemas import ProductUnitCreate, ProductUnitUpdate
from app.modules.products.unit_service import shared_unit


class ProductUnitService(ResourceService[ProductUnit, ProductUnitCreate, ProductUnitUpdate]):
    repository = ProductUnitRepository

    async def validate(self, values: Mapping[str, Any], record: ProductUnit | None) -> None:
        """Produk lalu satuan dikunci `FOR SHARE` (urutan di `UnitService`) dan dibaca ulang, jadi
        satuan stok produk dan dasar satuannya tetap sampai transaksi selesai."""
        unit_id = values.get("unit_id")
        if unit_id is None or (record is not None and unit_id == record.unit_id):
            return
        product_id = values["product_id"] if record is None else record.product_id
        product = await ProductRepository(self.session).shared(product_id)
        unit = await shared_unit(self.session, unit_id)
        if product is None or unit is None:
            raise RecordReferenceInvalid()
        if unit.base_unit_id != product.unit_id:
            raise RecordFieldInvalid("unit_id", "products.unit_other_kind")
