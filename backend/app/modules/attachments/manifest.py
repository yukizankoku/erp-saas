"""Manifest modul lampiran (CORE-ATT, CORE-MOD-01, ADR 0012). Tanpa menu."""

from app.core.modules.manifest import ModuleManifest

manifest = ModuleManifest(
    key="attachments",
    name="module.attachments",
    version="1.0.0",
    icon="paperclip",
    core=True,
    permissions="app.modules.attachments.permissions",
)
