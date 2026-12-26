"""Registrasi model org yang boleh diberi field kustom (ADR 0014 §1). Diimpor oleh `services.py`."""

from app.framework.custom_fields.registry import customizable
from app.modules.org.models import Branch, Company, Warehouse
from app.modules.org.repositories import BranchRepository, CompanyRepository, WarehouseRepository


def register_custom_fields() -> None:
    for key, model, repository in (
        ("org.company", Company, CompanyRepository),
        ("org.branch", Branch, BranchRepository),
        ("org.warehouse", Warehouse, WarehouseRepository),
    ):
        if not customizable.is_registered(key):
            customizable.register(key, model, repository)


register_custom_fields()
