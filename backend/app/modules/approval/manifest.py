"""Manifest modul approval (CORE-MOD-01, ADR 0012, ADR 0018)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="approval",
    name="module.approval",
    version="1.0.0",
    icon="check-circle",
    core=True,
    depends_on=("org", "iam", "audit", "notifications"),
    permissions="app.modules.approval.permissions",
    menu=(
        MenuItem(
            key="approval.inbox",
            label="menu.approval.inbox",
            order=5,
            route="/approvals",
            permission="core.approval.view",
        ),
        MenuItem(
            key="approval.flows",
            label="menu.approval.flows",
            order=95,
            route="/settings/approval-flows",
            permission="core.approval.view",
        ),
    ),
)
