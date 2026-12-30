"""Memuat manifest semua modul, deklarasi permission-nya, dan `module_registry` (ADR 0008 §3, 0012).

Modul baru menambahkan manifest-nya ke `MANIFESTS`; modul hasil `scripts/new_module.py` masuk
lewat `generated.py`. Impor `permissions.py` tiap manifest dilakukan
di sini sebelum validasi dan sebelum `require_permission(...)` dievaluasi pada deklarasi route.
Manifest tak valid (dependensi hilang, siklus, duplikat, permission menu tak terdaftar) membuat
impor ini — jadi startup aplikasi — gagal (fail fast).
"""

from importlib import import_module

from app.core.iam.registry import registry
from app.core.modules.manifest import ModuleManifest
from app.core.modules.registry import ManifestError, ModuleRegistry
from app.modules import generated
from app.modules.approval.manifest import manifest as _approval
from app.modules.attachments.manifest import manifest as _attachments
from app.modules.audit.manifest import manifest as _audit
from app.modules.auth.manifest import manifest as _auth
from app.modules.currency.manifest import manifest as _currency
from app.modules.enablement.manifest import manifest as _enablement
from app.modules.fields.manifest import manifest as _fields
from app.modules.iam.manifest import manifest as _iam
from app.modules.meta.manifest import manifest as _meta
from app.modules.notifications.manifest import manifest as _notifications
from app.modules.numbering.manifest import manifest as _numbering
from app.modules.org.manifest import manifest as _org
from app.modules.plans.manifest import manifest as _plans
from app.modules.recycle.manifest import manifest as _recycle
from app.modules.views.manifest import manifest as _views

MANIFESTS: tuple[ModuleManifest, ...] = (
    _auth,
    _org,
    _iam,
    _audit,
    _numbering,
    _enablement,
    _fields,
    _recycle,
    _currency,
    _notifications,
    _attachments,
    _approval,
    _meta,
    _plans,
    _views,
    *generated.GENERATED_MANIFESTS,
)


def _is_view_permission(code: str) -> bool:
    return registry.is_registered(code) and code.endswith(".view")


def load_module_registry(manifests: tuple[ModuleManifest, ...] = MANIFESTS) -> ModuleRegistry:
    for manifest in manifests:
        if manifest.permissions is not None:
            expected = f"app.modules.{manifest.key}."
            if not manifest.permissions.startswith(expected):
                raise ManifestError(
                    [f"{manifest.key}: permissions module must live under {expected!r}"]
                )
            import_module(manifest.permissions)
    return ModuleRegistry(manifests, is_view_permission=_is_view_permission)


module_registry = load_module_registry()

__all__ = ["MANIFESTS", "load_module_registry", "module_registry", "registry"]
