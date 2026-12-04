"""Permission modul enablement (ADR 0008 §3, ADR 0012). Diimpor oleh `app/modules/registry.py`.

`core.modules.view` = melihat status modul; `core.modules.configure` = aktif/nonaktifkan modul.
"""

from app.core.iam.registry import registry

MODULES_VIEW = "core.modules.view"
MODULES_CONFIGURE = "core.modules.configure"

registry.register_menu("core", "modules", actions=("view", "configure"), label_key="core.modules")
