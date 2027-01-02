# Dihasilkan scripts/new_module.py dari module.yaml. JANGAN diedit: akan ditulis ulang.
from app.core.iam.registry import registry

_ACTIONS = ("view", "create", "edit", "delete", "restore", "import", "export")

for _menu in ("account",):
    registry.register_menu("accounting", _menu, actions=_ACTIONS, label_key=f"accounting.{_menu}")
registry.register_menu(
    "accounting",
    "period",
    actions=(
        "view",
        "edit",
        "configure",
    ),
    label_key="accounting.period",
)
registry.register_menu(
    "accounting",
    "journal",
    actions=(
        "view",
        "create",
        "edit",
        "delete",
        "approve",
        "configure",
    ),
    label_key="accounting.journal",
)
registry.register_menu(
    "accounting",
    "account_role",
    actions=(
        "view",
        "configure",
    ),
    label_key="accounting.account_role",
)
