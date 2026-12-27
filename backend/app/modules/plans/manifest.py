"""Manifest modul paket & pemakaian (CORE-MOD-01, ADR 0012, ADR 0020)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="plans",
    name="module.plans",
    version="1.0.0",
    icon="gauge",
    core=True,
    depends_on=("org", "iam", "attachments", "notifications"),
    permissions="app.modules.plans.permissions",
    menu=(
        MenuItem(
            key="plans.usage",
            label="menu.plans.usage",
            order=86,
            route="/settings/plan",
            permission="core.plan.view",
        ),
    ),
)
