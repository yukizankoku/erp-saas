"""Permission Recycle Bin (ADR 0008 §3, ADR 0013). Diimpor oleh `app/modules/registry.py`.

`core.recycle.view` = melihat/mencari; `core.recycle.restore` dan `core.recycle.purge` terpisah
(CORE-REC-05): memulihkan tidak otomatis boleh menghapus permanen.
"""

from app.core.iam.registry import registry

RECYCLE_VIEW = "core.recycle.view"
RECYCLE_RESTORE = "core.recycle.restore"
RECYCLE_PURGE = "core.recycle.purge"

registry.register_menu(
    "core", "recycle", actions=("view", "restore", "purge"), label_key="core.recycle"
)
