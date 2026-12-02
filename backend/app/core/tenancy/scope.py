"""`DataScope`: batas data per user dalam satu tenant (CORE-IAM-05, ADR 0008 §6). Tanpa SQLAlchemy.

Deny-by-default: scope kosong (tanpa baris scope dan `all = False`) tidak melihat data ber-dimensi
company/cabang/gudang apa pun. Scope hanya diterapkan lapis aplikasi (bukan RLS).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

_EMPTY: frozenset[UUID] = frozenset()


@dataclass(frozen=True, slots=True)
class DataScope:
    all: bool = False
    full_companies: frozenset[UUID] = _EMPTY  # seluruh data company (baris hanya company_id)
    visible_companies: frozenset[UUID] = _EMPTY  # company yang punya baris scope apa pun
    branch_ids: frozenset[UUID] = _EMPTY
    warehouse_ids: frozenset[UUID] = _EMPTY

    @classmethod
    def from_rows(
        cls, rows: Iterable[tuple[UUID, UUID | None, UUID | None]], *, scope_all: bool = False
    ) -> "DataScope":
        """Dari baris `(company_id, branch_id, warehouse_id)`; `scope_all` = semua data tenant."""
        full: set[UUID] = set()
        visible: set[UUID] = set()
        branches: set[UUID] = set()
        warehouses: set[UUID] = set()
        for company_id, branch_id, warehouse_id in rows:
            visible.add(company_id)
            if branch_id is not None:
                branches.add(branch_id)
            elif warehouse_id is not None:
                warehouses.add(warehouse_id)
            else:
                full.add(company_id)
        return cls(
            all=scope_all,
            full_companies=frozenset(full),
            visible_companies=frozenset(visible),
            branch_ids=frozenset(branches),
            warehouse_ids=frozenset(warehouses),
        )

    def can_access_company(self, company_id: UUID) -> bool:
        """`X-Company-Id` valid bila scope `all` atau company termasuk yang terlihat."""
        return self.all or company_id in self.visible_companies
