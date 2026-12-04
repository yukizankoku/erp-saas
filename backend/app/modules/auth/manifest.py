"""Manifest modul auth (CORE-MOD-01, ADR 0012): core, tanpa menu & permission."""

from app.core.modules.manifest import ModuleManifest

manifest = ModuleManifest(key="auth", name="module.auth", version="1.0.0", icon="key", core=True)
