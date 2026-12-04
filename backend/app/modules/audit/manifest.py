"""Manifest modul audit (CORE-MOD-01, ADR 0012)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="audit",
    name="module.audit",
    version="1.0.0",
    icon="history",
    core=True,
    permissions="app.modules.audit.permissions",
    menu=(
        MenuItem(
            key="audit.log",
            label="menu.audit.log",
            order=95,
            route="/audit",
            permission="core.audit.view",
        ),
    ),
)
