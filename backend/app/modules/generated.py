# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from importlib import import_module

from fastapi import APIRouter

from app.core.modules.manifest import ModuleManifest
from app.modules.contacts.generated.manifest import manifest as _contacts

GENERATED_MODULES: tuple[str, ...] = ("contacts",)
GENERATED_MANIFESTS: tuple[ModuleManifest, ...] = (_contacts,)


def load_models() -> None:
    for name in GENERATED_MODULES:
        import_module(f"app.modules.{name}.generated.models")


def generated_routers() -> list[APIRouter]:
    return [
        import_module(f"app.modules.{name}.generated.controllers").router
        for name in GENERATED_MODULES
    ]
