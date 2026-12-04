"""Manifest modul enablement (CORE-MOD-01/02, ADR 0012)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="enablement",
    name="module.enablement",
    version="1.0.0",
    icon="toggle",
    core=True,
    depends_on=("org",),
    permissions="app.modules.enablement.permissions",
    menu=(
        MenuItem(
            key="enablement.modules",
            label="menu.enablement.modules",
            order=85,
            route="/settings/modules",
            permission="core.modules.view",
        ),
    ),
)
