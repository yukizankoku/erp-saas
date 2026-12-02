"""Permission modul iam (ADR 0008 §3). Diimpor oleh `app/modules/registry.py`."""

from app.core.iam.registry import registry

for _menu in ("member", "role"):
    registry.register_menu(
        "iam",
        _menu,
        actions=("view", "create", "edit", "delete", "configure"),
        label_key=f"iam.{_menu}",
    )
