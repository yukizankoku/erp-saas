"""Konversi satuan produk: pintu publik untuk modul lain (#421, ADR 0023 §3).

Isi satuan sebuah produk: satuan stok = 1; satuan produk (`product_unit`) mengalahkan
`Unit.factor`; selain turunan satuan stok ditolak. Jumlah disimpan 6 desimal, dan konversi yang
tidak kembali persis ke jumlah semula ditolak. Hasil yang lolos berbeda paling banyak 0,0000005 dari
nilai tepatnya, karena pembulatan 6 desimal.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordFieldInvalid, RecordNotFound
from app.modules.products.generated.models import Product, ProductUnit
from app.modules.products.generated.repositories import (
    ProductRepository,
    ProductUnitRepository,
    UnitRepository,
)

_SCALE = Decimal("0.000001")  # NUMERIC(20,6)
_LIMIT = Decimal(10) ** 14
_PRECISION = 60  # jumlah 20 digit x isi 20 digit tanpa pembulatan antara


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(_SCALE, rounding=ROUND_HALF_UP)


def _convert(quantity: Decimal, factor: Decimal, *, into_base: bool) -> Decimal:
    """Hasil 6 desimal, hanya bila kebalikannya menghasilkan `quantity` yang sama persis."""
    if not quantity.is_finite() or abs(quantity) >= _LIMIT:
        raise RecordFieldInvalid("quantity", "products.quantity_out_of_range")
    with localcontext(prec=_PRECISION):
        result = quantity * factor if into_base else quantity / factor
        result = _quantize(result)
        if abs(result) >= _LIMIT:
            raise RecordFieldInvalid("quantity", "products.quantity_out_of_range")
        back = result / factor if into_base else result * factor
        # `back` dibandingkan dengan jumlah asli, jadi masukan lebih dari 6 desimal juga ditolak.
        if _quantize(back) != quantity:
            raise RecordFieldInvalid("quantity", "products.quantity_not_exact")
    return result


def to_base(quantity: Decimal, factor: Decimal) -> Decimal:
    """Jumlah dalam satuan berisi `factor` → satuan stok."""
    return _convert(quantity, factor, into_base=True)


def from_base(quantity: Decimal, factor: Decimal) -> Decimal:
    """Jumlah dalam satuan stok → satuan berisi `factor`."""
    return _convert(quantity, factor, into_base=False)


@dataclass(frozen=True, slots=True)
class BarcodeMatch:
    product_id: UUID
    unit_id: UUID
    factor: Decimal  # isi dalam satuan stok produk


class UnitConversion:
    """Membaca lewat repository, jadi tunduk pada tenant, company aktif, dan scope pemanggil.
    Tidak mengunci: dokumen menyimpan isi dan jumlah dasarnya saat dibuat (ADR 0023 §3)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.products = ProductRepository(session)
        self.units = UnitRepository(session)
        self.product_units = ProductUnitRepository(session)

    async def factor(self, product_id: UUID, unit_id: UUID) -> Decimal:
        await ensure_tenant_bound(self.session)
        product = await self.products.get(product_id)
        if product is None:
            raise RecordNotFound()
        if unit_id == product.unit_id:
            return Decimal(1)
        unit = await self.units.get(unit_id)
        if unit is None or unit.base_unit_id != product.unit_id or unit.factor is None:
            raise RecordFieldInvalid("unit_id", "products.unit_other_kind")
        own = self.product_units.select().where(
            ProductUnit.product_id == product_id, ProductUnit.unit_id == unit_id
        )
        row = (await self.session.scalars(own)).one_or_none()
        return unit.factor if row is None else row.factor

    async def to_base(self, product_id: UUID, unit_id: UUID, quantity: Decimal) -> Decimal:
        return to_base(quantity, await self.factor(product_id, unit_id))

    async def from_base(self, product_id: UUID, unit_id: UUID, quantity: Decimal) -> Decimal:
        return from_base(quantity, await self.factor(product_id, unit_id))

    async def find_by_barcode(self, company_id: UUID, barcode: str) -> BarcodeMatch | None:
        """Produk (satuan stok) atau satuan produk aktif pemilik barcode di company itu."""
        await ensure_tenant_bound(self.session)
        products = self.products.select().where(
            Product.company_id == company_id, Product.barcode == barcode
        )
        if product := (await self.session.scalars(products)).one_or_none():
            return BarcodeMatch(product.id, product.unit_id, Decimal(1))
        rows = self.product_units.select().where(
            ProductUnit.company_id == company_id, ProductUnit.barcode == barcode
        )
        if row := (await self.session.scalars(rows)).one_or_none():
            return BarcodeMatch(row.product_id, row.unit_id, row.factor)
        return None
