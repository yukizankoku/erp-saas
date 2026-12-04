"""Memuat deklarasi permission semua modul sebelum router dipasang (ADR 0008 §3).

Modul baru menambahkan impor `permissions.py`-nya di sini sehingga registry lengkap saat startup
dan test. Impor ini wajib sebelum `require_permission(...)` dievaluasi pada deklarasi route.
"""

from app.core.iam.registry import registry
from app.modules.audit import permissions as _audit_permissions  # noqa: F401
from app.modules.iam import permissions as _iam_permissions  # noqa: F401
from app.modules.numbering import permissions as _numbering_permissions  # noqa: F401
from app.modules.org import permissions as _org_permissions  # noqa: F401

__all__ = ["registry"]
