"""Permission modul org (ADR 0008 §3). Diimpor oleh `app/modules/registry.py`."""

from app.core.iam.registry import registry

_ACTIONS = ("view", "create", "edit", "delete", "restore", "import", "export", "configure")

for _menu in ("company", "branch", "warehouse"):
    registry.register_menu("org", _menu, actions=_ACTIONS, label_key=f"org.{_menu}")
