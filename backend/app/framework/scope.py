"""Penyusun kriteria scope data (CORE-IAM-05, ADR 0008 §6).

Model mendeklarasikan dimensinya: `__scope_columns__ = {"company": "company_id", "branch": ...}`
(subset `company|branch|warehouse` → nama atribut). Model tanpa deklarasi tidak dibatasi scope.
Scope hanya lapis aplikasi (tidak di-RLS-kan): query di luar `TenantRepository` wajib memakai
`scope_criteria`. Tanpa baris scope dan tanpa `all` → tidak melihat apa pun (deny-by-default).
"""

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from app.core.tenancy.scope import DataScope

DIMENSIONS = ("company", "branch", "warehouse")


def scope_columns(model: type) -> Mapping[str, str]:
    columns: Mapping[str, str] = getattr(model, "__scope_columns__", {})
    return columns


def company_of(record: Any, default: UUID | None) -> UUID | None:
    """Company pemilik record menurut `__scope_columns__` (company sendiri = `id`-nya)."""
    column = scope_columns(type(record)).get("company")
    company: UUID | None = getattr(record, column) if column else default
    return company


def scope_criteria(model: type, scope: DataScope) -> sa.ColumnElement[bool]:
    """Kriteria baris yang terlihat bagi `scope` (aturan ADR 0008 §6)."""
    cols = scope_columns(model)
    if scope.all or not cols:
        return sa.true()
    company = getattr(model, cols["company"]) if "company" in cols else None
    branch = getattr(model, cols["branch"]) if "branch" in cols else None
    warehouse = getattr(model, cols["warehouse"]) if "warehouse" in cols else None
    finer: list[sa.ColumnElement[bool]] = []  # cabang/gudang: hanya berlaku di company terlihat
    if branch is not None and scope.branch_ids:
        finer.append(branch.in_(scope.branch_ids))
    if warehouse is not None and scope.warehouse_ids:
        finer.append(warehouse.in_(scope.warehouse_ids))
    if company is None:
        return sa.or_(*finer) if finer else sa.false()
    parts: list[sa.ColumnElement[bool]] = []
    if scope.full_companies:
        parts.append(company.in_(scope.full_companies))
    if branch is None and warehouse is None:
        if scope.visible_companies:
            parts.append(company.in_(scope.visible_companies))
    elif finer and scope.visible_companies:
        parts.append(sa.and_(company.in_(scope.visible_companies), sa.or_(*finer)))
    return sa.or_(*parts) if parts else sa.false()


def active_company_criteria(model: type, company_id: UUID | None) -> sa.ColumnElement[bool]:
    """`company = company aktif` (X-Company-Id); `Company` dikecualikan agar daftar tampil."""
    cols = scope_columns(model)
    if company_id is None or "company" not in cols:
        return sa.true()
    if getattr(model, "__active_company_filter__", True) is False:
        return sa.true()
    return getattr(model, cols["company"]) == company_id  # type: ignore[no-any-return]


def row_in_scope(model: type, scope: DataScope, value_of: Callable[[str], Any]) -> bool:
    """Padanan Python `scope_criteria` untuk nilai yang akan ditulis (`value_of(nama atribut)`)."""
    cols = scope_columns(model)
    if scope.all or not cols:
        return True
    company = value_of(cols["company"]) if "company" in cols else None
    branch = value_of(cols["branch"]) if "branch" in cols else None
    warehouse = value_of(cols["warehouse"]) if "warehouse" in cols else None
    if company is not None and company in scope.full_companies:
        return True
    if "company" in cols and (company is None or company not in scope.visible_companies):
        return False
    if "branch" not in cols and "warehouse" not in cols:
        return company is not None
    # Setiap dimensi non-null harus tercakup (bukan salah satu): gudang dari cabang lain, atau
    # cabang di luar scope, ditolak. Cabang gudang tak di-resolve (tanpa lookup) → fail-closed.
    if branch is None and warehouse is None:
        return False  # baris level company, padahal company tidak penuh
    if branch is not None and branch not in scope.branch_ids:
        return False
    if warehouse is not None and warehouse not in scope.warehouse_ids:
        # Gudang = baris itu sendiri (`warehouse` → `id`): cabangnya (sudah tercakup) sama dengan
        # cabang baris, jadi cakupan cabang meliputi gudang. FK gudang di model lain tidak.
        own = cols.get("warehouse") == "id"
        return own and branch is not None
    return True
