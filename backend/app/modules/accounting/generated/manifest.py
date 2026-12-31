# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="accounting",
    name="module.accounting",
    version="1.0.0",
    icon="book",
    permissions="app.modules.accounting.generated.permissions",
    depends_on=("org",),
    menu=(
        MenuItem(
            key="accounting",
            label="menu.accounting",
            order=60,
            children=(
                MenuItem(
                    key="accounting.account",
                    label="menu.accounting.account",
                    order=10,
                    route="/accounting/accounts",
                    permission="accounting.account.view",
                    model="accounting.account",
                ),
                MenuItem(
                    key="accounting.period",
                    label="menu.accounting.period",
                    order=20,
                    route="/accounting/periods",
                    permission="accounting.period.view",
                ),
            ),
        ),
    ),
)
