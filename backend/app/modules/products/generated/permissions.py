# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.core.iam.registry import registry

_ACTIONS = ("view", "create", "edit", "delete", "restore", "import", "export")

for _menu in (
    "product",
    "category",
    "unit",
    "product_unit",
):
    registry.register_menu("products", _menu, actions=_ACTIONS, label_key=f"products.{_menu}")
