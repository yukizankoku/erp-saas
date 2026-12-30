"""Manifest modul views (CORE-UX-01, ADR 0019 §3). Tanpa permission/menu: akses via `view` model."""

from app.core.modules.manifest import ModuleManifest

manifest = ModuleManifest(
    key="views",
    name="module.views",
    version="1.0.0",
    icon="bookmark",
    core=True,
    depends_on=("meta",),
)
