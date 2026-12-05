"""Manifest modul recycle (CORE-REC, ADR 0012/0013)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="recycle",
    name="module.recycle",
    version="1.0.0",
    icon="trash",
    core=True,
    permissions="app.modules.recycle.permissions",
    menu=(
        MenuItem(
            key="recycle.bin",
            label="menu.recycle.bin",
            order=96,
            route="/recycle-bin",
            permission="core.recycle.view",
        ),
    ),
)
