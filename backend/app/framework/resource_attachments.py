"""Lampiran untuk setiap sumber daya terdaftar (ADR 0009, ADR 0021 §9).

Model cukup menyatakan `__attachment_parent__ = "<kunci sumber daya>"`: hak aksesnya mengikuti
record induk, dan lampiran ikut terhapus serta terpulihkan bersamanya (`TenantRepository`, Recycle
Bin). Modul tidak menulis pemeriksanya sendiri.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.context import get_context
from app.framework.approval import ensure_not_approval_locked, spec_of
from app.framework.attachments.access import (
    Action,
    Caller,
    ParentAccessRegistry,
    parent_access,
    parent_class,
)
from app.framework.errors import PermissionDenied, RecordNotFound
from app.framework.recycle import can_be_posted
from app.framework.resource_registry import Resource, resources
from app.framework.ui_meta import permission_code


class ResourceAttachmentAccess:
    """`view` pada induk untuk membaca, `edit` untuk mengunggah; keduanya dalam scope pemanggil."""

    def __init__(self, resource: Resource) -> None:
        self.resource = resource

    async def check(
        self, session: AsyncSession, parent_id: UUID, action: Action, caller: Caller
    ) -> None:
        from app.modules.enablement.service import module_enabled  # lokal: impor melingkar

        # Izin DULU, tanpa memuat induk: jawabannya sama untuk induk yang ada maupun tidak.
        needed = permission_code(self.resource.ui, "view" if action == "read" else "edit")
        if needed not in caller.permissions:
            raise PermissionDenied()
        if not await module_enabled(session, self.resource.key.split(".")[0]):
            raise RecordNotFound()
        context = get_context()
        if context is None or context.scope is None:
            raise RecordNotFound()  # tanpa scope, repository tidak membatasi apa pun
        records = self.resource.repository(session)
        # Tenant, scope, dan company aktif sudah membatasi. Dokumen yang bisa disetujui atau
        # diposting dikunci sebelum baris lampirannya: pengajuan atau posting yang bersamaan
        # menunggu, jadi berkasnya tidak berubah di tengah jalan.
        model = records.model
        locks = action == "write" and (spec_of(model) is not None or can_be_posted(model))
        record = await (records.locked(parent_id) if locks else records.get(parent_id))
        if record is None:
            raise RecordNotFound()
        if action == "write":
            records.check_write_scope(lambda attr: getattr(record, attr))
            ensure_not_approval_locked(record)  # penyetuju menilai berkas yang sama dgn pengaju


def register_resource_attachments(registry: ParentAccessRegistry = parent_access) -> None:
    """Dipanggil sekali saat startup, setelah semua sumber daya terdaftar."""
    from app.modules.registry import module_registry  # lokal: impor melingkar

    for key in resources:
        resource = resources.require(key)
        parent: str | None = getattr(resource.model, "__attachment_parent__", None)
        if parent is None:
            continue
        if parent != key:
            raise ValueError(f"{resource.model.__name__}.__attachment_parent__ must be {key!r}")
        if module_registry.get(key.split(".")[0]) is None:
            raise ValueError(
                f"{key!r} has no module manifest"
            )  # kalau tidak, dianggap selalu aktif
        if not registry.is_registered(key):  # modul boleh memasang pemeriksanya sendiri
            registry.register(key, ResourceAttachmentAccess(resource))
    for key in registry.registered():
        # Tanpa modelnya, dokumen itu lolos dari catatan penyunting, larangan hapus, dan purge.
        if parent_class(key) is None:
            raise ValueError(f"no model declares __attachment_parent__ = {key!r}")
