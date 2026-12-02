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


def scope_criteria(model: type, scope: DataScope) -> sa.ColumnElement[bool]:
    """Kriteria baris yang terlihat bagi `scope` (aturan ADR 0008 §6)."""
    cols = scope_columns(model)
    if scope.all or not cols:
        return sa.true()
    parts: list[sa.ColumnElement[bool]] = []
    company = getattr(model, cols["company"]) if "company" in cols else None
    branch = getattr(model, cols["branch"]) if "branch" in cols else None
    warehouse = getattr(model, cols["warehouse"]) if "warehouse" in cols else None
    if company is not None:
        if scope.full_companies:
            parts.append(company.in_(scope.full_companies))
        if branch is None and warehouse is None and scope.visible_companies:
            parts.append(company.in_(scope.visible_companies))
    if branch is not None and scope.branch_ids:
        parts.append(branch.in_(scope.branch_ids))
    if warehouse is not None and scope.warehouse_ids:
        parts.append(warehouse.in_(scope.warehouse_ids))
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
    if "branch" not in cols and "warehouse" not in cols:
        return company is not None and company in scope.visible_companies
    if branch is not None and branch in scope.branch_ids:
        return True
    return warehouse is not None and warehouse in scope.warehouse_ids
