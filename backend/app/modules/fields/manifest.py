"""Manifest modul fields: dynamic fields (CORE-DYN, ADR 0014); tanpa menu sebelum UI/HTTP."""

from app.core.modules.manifest import ModuleManifest

manifest = ModuleManifest(
    key="fields",
    name="module.fields",
    version="1.0.0",
    icon="sliders",
    core=True,
    depends_on=("org",),
    permissions="app.modules.fields.permissions",
)
