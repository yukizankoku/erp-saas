"""Error aktivasi modul (pesan id+en di `app.framework.errors._MESSAGES`)."""

from app.framework.errors import RecordError


class ModuleUnknown(RecordError):
    code = "module.unknown"
    status_code = 404


class ModuleCoreImmutable(RecordError):
    code = "module.core_immutable"
    status_code = 409


class ModuleDependencyMissing(RecordError):
    """Mengaktifkan modul yang dependensinya belum aktif."""

    code = "module.dependency_missing"
    status_code = 409


class ModuleInUse(RecordError):
    """Menonaktifkan modul yang masih dibutuhkan modul aktif lain."""

    code = "module.in_use"
    status_code = 409


class ModuleTenantDisabled(RecordError):
    """Override company tak bisa mengaktifkan modul yang nonaktif di tenant."""

    code = "module.tenant_required"
    status_code = 409


class ModuleDisabled(RecordError):
    """Modul nonaktif (atau tanpa konteks tenant): 404, fail-closed."""

    code = "module.disabled"
    status_code = 404
