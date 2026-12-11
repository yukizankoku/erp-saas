"""Permission modul currency (ADR 0008 §3, ADR 0016). Diimpor oleh `app/modules/registry.py`.

`core.currency.view` = melihat mata uang & kurs; `core.currency.configure` = mengelola kurs.
(Aksi `manage` tidak ada di katalog aksi; `configure` adalah padanan resminya.)
"""

from app.core.iam.registry import registry

CURRENCY_VIEW = "core.currency.view"
CURRENCY_CONFIGURE = "core.currency.configure"

registry.register_menu("core", "currency", actions=("view", "configure"), label_key="core.currency")
