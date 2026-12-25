"""Manifest modul paket & pemakaian (CORE-MOD-01, ADR 0012, ADR 0020). Menu menyusul bersama UI."""

from app.core.modules.manifest import ModuleManifest

manifest = ModuleManifest(
    key="plans",
    name="module.plans",
    version="1.0.0",
    icon="gauge",
    core=True,
    depends_on=("org", "iam", "attachments"),
    permissions="app.modules.plans.permissions",
)
