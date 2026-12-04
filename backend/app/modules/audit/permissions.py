"""Permission modul audit (ADR 0008 §3, ADR 0010). Diimpor oleh `app/modules/registry.py`.

`core.audit.view` = melihat riwayat/pencarian audit. Tidak ada aksi ubah/hapus: audit append-only.
"""

from app.core.iam.registry import registry

AUDIT_VIEW = "core.audit.view"

registry.register_menu("core", "audit", actions=("view",), label_key="core.audit")
