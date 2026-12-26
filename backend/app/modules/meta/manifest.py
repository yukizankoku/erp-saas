"""Manifest modul meta (UI-META-2, ADR 0019). Tanpa permission/menu: akses via `view` entitas."""

from app.core.modules.manifest import ModuleManifest

manifest = ModuleManifest(
    key="meta",
    name="module.meta",
    version="1.0.0",
    icon="layout",
    core=True,
)
