"""Permission modul fields (ADR 0014 §13). Diimpor oleh `app/modules/registry.py`.

`core.fields.view` = melihat konfigurasi definisi; `core.fields.configure` = buat/ubah/hapus.
Membaca metadata untuk form dan menulis nilai mengikuti permission model induk.
"""

from app.core.iam.registry import registry
from app.framework.custom_fields.service import FIELDS_CONFIGURE, FIELDS_VIEW

registry.register_menu("core", "fields", actions=("view", "configure"), label_key="core.fields")

__all__ = ["FIELDS_CONFIGURE", "FIELDS_VIEW"]
