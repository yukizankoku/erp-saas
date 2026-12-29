"""Registry `ParentAccessChecker`: siapa boleh mengakses lampiran suatu induk (deny-by-default).

Setiap modul mendaftarkan checker untuk model induknya (`parent_model`, mis. `org.company`).
Model yang tidak terdaftar ditolak (`ParentForbidden`). Izin dua lapis (ADR 0009 addendum): router
sudah mensyaratkan permission lampiran (`core.attachments.*`); checker induk menambah syarat
permission modul induk (mis. `org.company.view` untuk "read", `org.company.edit` untuk "write").
Urutan wajib checker: (1) permission induk dulu → `PermissionDenied` (403) tanpa memuat induk,
sehingga tak ada oracle keberadaan induk; (2) muat induk lewat repository tenant-scoped; (3) cek
`DataScope` pemanggil. Induk tak ada / tenant lain / soft delete / di luar scope → `RecordNotFound`.
"""

from typing import Any, Literal, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import Base
from app.core.tenancy.scope import DataScope
from app.framework.attachments.errors import ParentForbidden

Action = Literal["read", "write"]
MAX_PARENT_MODEL_LENGTH = 64


class Caller(Protocol):
    """Izin pemanggil (dipenuhi `AccessContext` IAM tanpa framework mengimpor `app.modules.*`)."""

    @property
    def permissions(self) -> frozenset[str]: ...

    @property
    def scope(self) -> DataScope: ...


class ParentAccessChecker(Protocol):
    async def check(
        self, session: AsyncSession, parent_id: UUID, action: Action, caller: Caller
    ) -> None:
        """Diam = boleh; `PermissionDenied` = tanpa izin induk; `RecordNotFound` = tak terlihat;
        `ParentForbidden` = ditolak.

        Pemeriksa buatan modul untuk dokumen ber-`__approval__`: "write" wajib mengunci dokumennya
        (`repository.locked`) dan menolak yang `pending`, dan modelnya wajib menyatakan
        `__attachment_parent__` (diperiksa saat startup) supaya pengunggah tercatat sebagai
        penyunting (ADR 0018 §6). Model yang bisa diposting juga wajib dikunci."""
        ...


def parent_class(parent_model: str) -> type[Any] | None:
    """Model yang menyatakan `__attachment_parent__ = parent_model`."""
    claims = [
        mapper.class_
        for mapper in Base.registry.mappers
        if getattr(mapper.class_, "__attachment_parent__", None) == parent_model
    ]
    if len(claims) > 1:
        raise ValueError(f"several models declare __attachment_parent__ = {parent_model!r}")
    return claims[0] if claims else None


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

    def registered(self) -> list[str]:
        return sorted(self._checkers)

    def is_registered(self, parent_model: str) -> bool:
        return parent_model in self._checkers

    async def check(
        self,
        session: AsyncSession,
        parent_model: str,
        parent_id: UUID,
        action: Action,
        caller: Caller,
    ) -> None:
        checker = self._checkers.get(parent_model)
        if checker is None:
            raise ParentForbidden()
        await checker.check(session, parent_id, action, caller)


# Registry proses; modul mendaftar saat startup (lihat `app/modules/org/attachments.py`).
parent_access = ParentAccessRegistry()
