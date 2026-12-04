"""Permission modul numbering (ADR 0008 §3, ADR 0011). Diimpor oleh `app/modules/registry.py`.

`core.numbering.view` = melihat seri; `core.numbering.configure` = buat/ubah/nonaktifkan seri.
(Aksi `manage` tidak ada di katalog aksi; `configure` adalah padanan resminya.)
"""

from app.core.iam.registry import registry

NUMBERING_VIEW = "core.numbering.view"
NUMBERING_CONFIGURE = "core.numbering.configure"

registry.register_menu(
    "core", "numbering", actions=("view", "configure"), label_key="core.numbering"
)
