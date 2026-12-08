"""Permission modul notifications (ADR 0008 §3, ADR 0017). Diimpor oleh `app/modules/registry.py`.

Notifikasi bersifat milik pribadi (swalayan): `core.notifications.view` = melihat notifikasi &
preferensi SENDIRI; `core.notifications.edit` = tandai dibaca & ubah preferensi SENDIRI. Isolasi
antar-user dijaga repository (filter `user_id`), bukan permission.
"""

from app.core.iam.registry import registry

NOTIFICATIONS_VIEW = "core.notifications.view"
NOTIFICATIONS_EDIT = "core.notifications.edit"

registry.register_menu(
    "core", "notifications", actions=("view", "edit"), label_key="core.notifications"
)
