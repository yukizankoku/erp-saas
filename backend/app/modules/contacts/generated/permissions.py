# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.core.iam.registry import registry

_ACTIONS = ("view", "create", "edit", "delete", "restore", "import", "export")

for _menu in (
    "category",
    "contact",
    "address",
    "person",
    "payment_term",
):
    registry.register_menu("contacts", _menu, actions=_ACTIONS, label_key=f"contacts.{_menu}")
