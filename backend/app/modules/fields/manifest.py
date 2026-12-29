"""Manifest modul fields: dynamic fields (CORE-DYN, ADR 0014)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="fields",
    name="module.fields",
    version="1.0.0",
    icon="sliders",
    core=True,
    depends_on=("org",),
    permissions="app.modules.fields.permissions",
    menu=(
        MenuItem(
            key="fields.definition",
            label="menu.fields.definition",
            order=85,
            route="/settings/custom-fields",
            permission="core.fields.view",
        ),
    ),
)
