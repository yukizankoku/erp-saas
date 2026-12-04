"""Registry `ParentAccessChecker`: siapa boleh mengakses lampiran suatu induk (deny-by-default).

Setiap modul mendaftarkan checker untuk model induknya (`parent_model`, mis. `org.company`).
Model yang tidak terdaftar ditolak (`ParentForbidden`). Checker memuat induk lewat repository
tenant-scoped: induk tak ada / milik tenant lain / sudah soft delete → `RecordNotFound`.

TODO(#64, P1-05): checker harus memanggil `require_permission(...)` bila RBAC merged; argumen
`action` ("read" | "write") disiapkan untuk memetakannya ke permission `<model>.read/.update`.
"""

from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.framework.attachments.errors import ParentForbidden

Action = Literal["read", "write"]
MAX_PARENT_MODEL_LENGTH = 64


class ParentAccessChecker(Protocol):
    async def check(self, session: AsyncSession, parent_id: UUID, action: Action) -> None:
        """Diam = boleh; `RecordNotFound` bila induk tak terlihat; `ParentForbidden` = ditolak."""
        ...


class ParentAccessRegistry:
    def __init__(self) -> None:
        self._checkers: dict[str, ParentAccessChecker] = {}

    def register(self, parent_model: str, checker: ParentAccessChecker) -> None:
        if not parent_model or len(parent_model) > MAX_PARENT_MODEL_LENGTH:
            raise ValueError("invalid parent_model")
        if parent_model in self._checkers:
            raise ValueError(f"parent_model {parent_model!r} is already registered")
        self._checkers[parent_model] = checker

    def unregister(self, parent_model: str) -> None:  # untuk test
        self._checkers.pop(parent_model, None)

    def is_registered(self, parent_model: str) -> bool:
        return parent_model in self._checkers

    async def check(
        self, session: AsyncSession, parent_model: str, parent_id: UUID, action: Action
    ) -> None:
        checker = self._checkers.get(parent_model)
        if checker is None:
            raise ParentForbidden()
        await checker.check(session, parent_id, action)


# Registry proses; modul mendaftar saat startup (lihat `app/modules/org/attachments.py`).
parent_access = ParentAccessRegistry()
