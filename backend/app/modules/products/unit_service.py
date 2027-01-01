"""Aturan bisnis products.unit: satuan dasar dan turunannya, satu tingkat (ADR 0023 §3)."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordFieldInvalid
from app.framework.plan_quota import prepare_quota_lock
from app.framework.resource import ResourceService
from app.modules.products.generated.models import Product, ProductUnit, Unit
from app.modules.products.generated.repositories import UnitRepository
from app.modules.products.generated.schemas import UnitCreate, UnitUpdate


class UnitService(ResourceService[Unit, UnitCreate, UnitUpdate]):
    """`1 lusin = 12 pcs`: lusin menunjuk satuan dasar pcs dengan isi 12. Satuan turunan tidak bisa
    menjadi dasar satuan lain, jadi konversi tidak pernah berantai atau berputar.

    Urutan kunci tetap untuk semua penulis satuan (#421): produk → satuan (seurutan id) → baris
    yang ditulis → kunci barcode di database. Pengubah satuan tidak pernah mengunci produk.
    Satuan produk memegang produk dan satuannya `FOR SHARE`; pengubah satuan stok atau satuan
    dasar mengunci tulis barisnya sebelum memeriksa pemakaian."""

    repository = UnitRepository

    async def validate(self, values: Mapping[str, Any], record: Unit | None) -> None:
        if record is not None and not {"base_unit_id", "factor"} & set(values):
            return
        base_id: UUID | None = values.get("base_unit_id", record and record.base_unit_id)
        factor = values.get("factor", record and record.factor)
        if base_id is None:
            if factor is not None:
                raise RecordFieldInvalid("factor", "products.factor_without_base")
            if record is not None and record.base_unit_id is not None:
                await self._ensure_not_packaging(record.id)
            return
        if factor is None:
            raise RecordFieldInvalid("factor", "products.factor_required")
        if record is None or base_id != record.base_unit_id:
            await self._ensure_base(base_id, record)
            if record is not None:  # sesudah `_ensure_base`: urutan kunci seurutan id
                await self._ensure_not_packaging(record.id)

    async def _ensure_base(self, base_id: UUID, record: Unit | None) -> None:
        """Satuan yang diubah dikunci tulis dan dasarnya `FOR SHARE`, seurutan id: dua perubahan
        bersamaan tidak bisa saling menjadikan yang lain dasarnya, sedangkan satuan dan produk lain
        dengan dasar yang sama tidak saling menunggu."""
        base = None
        for unit_id in sorted({base_id} if record is None else {base_id, record.id}):
            if unit_id == base_id:
                base = await shared_unit(self.session, unit_id)
            if record is not None and unit_id == record.id:
                await self.records.locked(unit_id)
        if base is None or base.base_unit_id is not None or (record and base_id == record.id):
            raise RecordFieldInvalid("base_unit_id", "products.base_unit_invalid")
        if record is not None and await self._used_as_base(record.id):
            raise RecordFieldInvalid("base_unit_id", "products.unit_is_base")

    async def _ensure_not_packaging(self, unit_id: UUID) -> None:
        """Satuan turunan yang dipakai satuan produk tidak pindah dasar. Seluruh tenant, termasuk
        isi Recycle Bin. Dikunci dulu: penulis satuan produk (`FOR SHARE`) ditunggu."""
        await self.records.locked(unit_id)
        tenant_id = await ensure_tenant_bound(self.session)
        used = sa.exists().where(ProductUnit.tenant_id == tenant_id, ProductUnit.unit_id == unit_id)
        if await self.session.scalar(sa.select(used)):
            raise RecordFieldInvalid("base_unit_id", "products.unit_in_product_unit")

    async def _used_as_base(self, unit_id: UUID) -> bool:
        """Dasar satuan lain atau satuan stok produk. Seluruh tenant, termasuk isi Recycle Bin:
        bila dipulihkan, data itu kembali memakai satuan ini."""
        tenant_id = await ensure_tenant_bound(self.session)
        derived = sa.exists().where(Unit.tenant_id == tenant_id, Unit.base_unit_id == unit_id)
        stocked = sa.exists().where(Product.tenant_id == tenant_id, Product.unit_id == unit_id)
        return bool(await self.session.scalar(sa.select(sa.or_(derived, stocked))))


async def shared_unit(session: AsyncSession, unit_id: UUID) -> Unit | None:
    """Satuan terbaru, `FOR SHARE`: tidak bisa berubah sampai transaksi ini selesai, tetapi pembaca
    lain dengan kunci yang sama tidak menunggu. Tunggu dibatasi 3 detik (409)."""
    await ensure_tenant_bound(session)
    await prepare_quota_lock(session, "unit lock")
    stmt = UnitRepository(session).select().where(Unit.id == unit_id).with_for_update(read=True)
    return (await session.scalars(stmt.execution_options(populate_existing=True))).one_or_none()


async def ensure_base_unit(session: AsyncSession, unit_id: UUID, field: str) -> None:
    """Satuan stok harus satuan dasar, dan tetap begitu sampai transaksi ini selesai."""
    unit = await shared_unit(session, unit_id)
    if unit is None or unit.base_unit_id is not None:
        raise RecordFieldInvalid(field, "products.stock_unit_invalid")
