"""Manifest modul notifications (CORE-MOD-01, ADR 0012). Lonceng ada di header, bukan menu."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="notifications",
    name="module.notifications",
    version="1.0.0",
    icon="bell",
    core=True,
    permissions="app.modules.notifications.permissions",
    menu=(
        MenuItem(
            key="notifications.preferences",
            label="menu.notifications.preferences",
            order=90,
            route="/settings/notifications",
            permission="core.notifications.view",
        ),
    ),
)
