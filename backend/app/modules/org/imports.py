"""Impor perusahaan, cabang, dan gudang dari xlsx/csv (CORE-IMX-03..06)."""

from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import RecordNotFound
from app.framework.list_export import FieldLabels
from app.modules.iam.access import AccessContext
from app.modules.org.exports import FIELD_LABELS
from app.modules.org.models import Branch, Company, Warehouse
from app.modules.org.repositories import BranchRepository, CompanyRepository, WarehouseRepository
from app.modules.org.schemas import (
    BranchCreate,
    BranchUpdate,
    CompanyCreate,
    CompanyUpdate,
    WarehouseCreate,
    WarehouseUpdate,
)
from app.modules.org.services import BranchService, CompanyService, WarehouseService

_Model = type[Company] | type[Branch] | type[Warehouse]
_EXAMPLES: Mapping[str, Mapping[str, str]] = {
    "org.company": {
        "code": "CTH",
        "legal_name": "PT Contoh Sejahtera",
        "functional_currency": "IDR",
        "timezone": "Asia/Jakarta",
        "default_language": "id",
        "fiscal_year_start_month": "1",
    },
    "org.branch": {"code": "CTH-01", "name": "Cabang Contoh", "timezone": "Asia/Jakarta"},
    "org.warehouse": {"code": "CTH-G1", "name": "Gudang Contoh"},
}
_PARTS: Mapping[str, tuple[type[Any], type[Any], type[BaseModel], type[BaseModel]]] = {
    "org.company": (CompanyService, CompanyRepository, CompanyCreate, CompanyUpdate),
    "org.branch": (BranchService, BranchRepository, BranchCreate, BranchUpdate),
    "org.warehouse": (WarehouseService, WarehouseRepository, WarehouseCreate, WarehouseUpdate),
}


class OrgImport:
    """`ImportAdapter` untuk tiga daftar org. Rujukan dicari lewat kode dulu, lalu nama persis, dan
    hanya di antara yang ada dalam scope pemanggil (company aktif bila dipilih)."""

    def __init__(self, session: AsyncSession, access: AccessContext, model_key: str) -> None:
        self.session, self.access, self.model_key = session, access, model_key
        self.service, self.repository, self._create, self._update = _PARTS[model_key]
        self.labels: FieldLabels = FIELD_LABELS[model_key]
        self.examples = _EXAMPLES[model_key]
        self.child = model_key != "org.company"
        self.keys: tuple[str, ...] = ("company_id", "code") if self.child else ("code",)
        active = access.company_id if self.child else None
        self.defaults: Mapping[str, Any] = {} if active is None else {"company_id": active}
        self._companies: list[tuple[UUID, str, str]] = []
        self._branches: list[tuple[UUID, UUID, str, str]] = []
        self._existing: dict[tuple[Any, ...], tuple[UUID, int]] = {}

    async def _rows(
        self, repository: Any, columns: Sequence[Any], criterion: sa.ColumnElement[bool]
    ) -> list[Any]:
        stmt = repository(self.session).select().where(criterion).with_only_columns(*columns)
        return list((await self.session.execute(stmt)).all())

    async def prepare(self, texts: Mapping[str, Collection[str]]) -> None:
        await ensure_tenant_bound(self.session)
        if self.child and (names := texts["company_id"]):
            self._companies = await self._rows(
                CompanyRepository,
                (Company.id, Company.code, Company.legal_name),
                sa.or_(Company.code.in_(names), Company.legal_name.in_(names)),
            )
            if self.access.company_id is not None:
                self._companies = [c for c in self._companies if c[0] == self.access.company_id]
        if branches := texts.get("branch_id"):
            self._branches = await self._rows(
                BranchRepository,
                (Branch.id, Branch.company_id, Branch.code, Branch.name),
                sa.or_(Branch.code.in_(branches), Branch.name.in_(branches)),
            )
        model: Any = self.repository.model
        keys = [getattr(model, k) for k in self.keys]
        found = await self._rows(
            self.repository, (model.id, model.version, *keys), model.code.in_(texts["code"])
        )
        self._existing = {tuple(row[2:]): (row[0], row[1]) for row in found}

    def resolve(self, column: str, text: str, values: Mapping[str, Any]) -> Sequence[UUID]:
        if column == "company_id":
            return _match(text, self._companies)
        company = values.get("company_id")
        return _match(
            text, ((i, code, name) for i, c, code, name in self._branches if c == company)
        )

    def _key(self, values: Mapping[str, Any]) -> tuple[Any, ...]:
        return tuple(values[k] for k in self.keys)

    def exists(self, keys: Mapping[str, Any]) -> bool:
        return self._key(keys) in self._existing

    async def create(self, values: dict[str, Any], custom: dict[str, Any]) -> None:
        data = self._create(**values, custom_fields=custom)
        await self.service(self.session).create(data, access=self.access)

    async def update(self, values: dict[str, Any], custom: dict[str, Any]) -> None:
        found = self._existing.get(self._key(values))
        if found is None:  # pragma: no cover - `exists` sudah memastikan
            raise RecordNotFound()
        changes = {k: v for k, v in values.items() if k not in self.keys}
        if custom:
            changes["custom_fields"] = custom
        if changes:
            await self.service(self.session).update(
                found[0], self._update(**changes), expected_version=found[1], access=self.access
            )


def _match(text: str, rows: Iterable[tuple[UUID, str, str]]) -> list[UUID]:
    rows = list(rows)
    by_code = [i for i, code, _ in rows if code == text]
    return by_code or [i for i, _, name in rows if name == text]
