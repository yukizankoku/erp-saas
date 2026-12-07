"""Manifest modul currency (CORE-MOD-01, ADR 0012, ADR 0016)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="currency",
    name="module.currency",
    version="1.0.0",
    icon="coins",
    core=True,
    depends_on=("org",),
    permissions="app.modules.currency.permissions",
    menu=(
        MenuItem(
            key="currency.rates",
            label="menu.currency.rates",
            order=90,
            route="/settings/exchange-rates",
            permission="core.currency.view",
        ),
    ),
)
