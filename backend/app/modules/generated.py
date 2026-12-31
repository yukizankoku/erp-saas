# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from importlib import import_module

from fastapi import APIRouter

from app.core.modules.manifest import ModuleManifest
from app.modules.accounting.generated.manifest import manifest as _accounting
from app.modules.contacts.generated.manifest import manifest as _contacts
from app.modules.products.generated.manifest import manifest as _products

GENERATED_MODULES: tuple[str, ...] = (
    "accounting",
    "contacts",
    "products",
)
GENERATED_MANIFESTS: tuple[ModuleManifest, ...] = (
    _accounting,
    _contacts,
    _products,
)


def load_models() -> None:
    for name in GENERATED_MODULES:
        import_module(f"app.modules.{name}.generated.models")


def generated_routers() -> list[APIRouter]:
    return [
        import_module(f"app.modules.{name}.generated.controllers").router
        for name in GENERATED_MODULES
    ]
