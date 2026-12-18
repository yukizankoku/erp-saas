"""Permission lampiran (ADR 0008 §3, ADR 0009 addendum). Diimpor oleh `app/modules/registry.py`.

`core.attachments.view` = daftar & unduh; `core.attachments.create` = minta upload & confirm.
Ini lapis pertama; lapis kedua (permission modul induk, mis. `org.company.view/edit`) dicek
checker induk di `ParentAccessRegistry`.
"""

from app.core.iam.registry import registry

ATTACHMENTS_VIEW = "core.attachments.view"
ATTACHMENTS_CREATE = "core.attachments.create"

registry.register_menu(
    "core", "attachments", actions=("view", "create"), label_key="core.attachments"
)
