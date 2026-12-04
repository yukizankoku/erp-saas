"""Manifest modul iam (CORE-MOD-01, ADR 0012)."""

from app.core.modules.manifest import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="iam",
    name="module.iam",
    version="1.0.0",
    icon="shield",
    core=True,
    depends_on=("auth",),
    permissions="app.modules.iam.permissions",
    menu=(
        MenuItem(
            key="iam",
            label="menu.iam",
            order=90,
            children=(
                MenuItem(
                    key="iam.member",
                    label="menu.iam.member",
                    order=10,
                    route="/iam/members",
                    permission="iam.member.view",
                ),
                MenuItem(
                    key="iam.role",
                    label="menu.iam.role",
                    order=20,
                    route="/iam/roles",
                    permission="iam.role.view",
                ),
            ),
        ),
    ),
)
