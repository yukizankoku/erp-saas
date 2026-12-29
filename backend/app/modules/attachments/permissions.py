"""Permission lampiran (ADR 0008 §3, ADR 0009 addendum). Diimpor oleh `app/modules/registry.py`.

`core.attachments.view` = daftar & unduh; `core.attachments.create` = minta upload & confirm;
`core.attachments.delete` = hapus satu berkas, termasuk milik orang lain (#319).
Ini lapis pertama; lapis kedua (permission modul induk, mis. `org.company.view/edit`) dicek
checker induk di `ParentAccessRegistry`.
"""

from app.core.iam.registry import registry

ATTACHMENTS_VIEW = "core.attachments.view"
ATTACHMENTS_CREATE = "core.attachments.create"
ATTACHMENTS_DELETE = "core.attachments.delete"

registry.register_menu(
    "core", "attachments", actions=("view", "create", "delete"), label_key="core.attachments"
)
