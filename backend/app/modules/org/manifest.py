"""Manifest modul org (CORE-MOD-01, ADR 0012)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="org",
    name="module.org",
    version="1.0.0",
    icon="building",
    core=True,
    permissions="app.modules.org.permissions",
    menu=(
        MenuItem(
            key="org",
            label="menu.org",
            order=10,
            children=(
                MenuItem(
                    key="org.company",
                    label="menu.org.company",
                    order=10,
                    route="/org/companies",
                    permission="org.company.view",
                ),
                MenuItem(
                    key="org.branch",
                    label="menu.org.branch",
                    order=20,
                    route="/org/branches",
                    permission="org.branch.view",
                ),
                MenuItem(
                    key="org.warehouse",
                    label="menu.org.warehouse",
                    order=30,
                    route="/org/warehouses",
                    permission="org.warehouse.view",
                ),
            ),
        ),
    ),
)
