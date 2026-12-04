"""Manifest modul numbering (CORE-MOD-01, ADR 0012)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="numbering",
    name="module.numbering",
    version="1.0.0",
    icon="hash",
    core=True,
    depends_on=("org",),
    permissions="app.modules.numbering.permissions",
    menu=(
        MenuItem(
            key="numbering.series",
            label="menu.numbering.series",
            order=80,
            route="/settings/numbering",
            permission="core.numbering.view",
        ),
    ),
)
