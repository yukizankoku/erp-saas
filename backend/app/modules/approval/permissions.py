"""Permission modul approval (ADR 0008 §3, ADR 0018 §7). Diimpor oleh `app/modules/registry.py`.

`view` = riwayat & inbox; `approve` = gerbang endpoint aksi (keabsahan per dokumen tetap dari
resolver approver saat aksi); `configure` = kelola flow/versi.
"""

from app.core.iam.registry import registry

APPROVAL_VIEW = "core.approval.view"
APPROVAL_APPROVE = "core.approval.approve"
APPROVAL_CONFIGURE = "core.approval.configure"

registry.register_menu(
    "core", "approval", actions=("view", "approve", "configure"), label_key="core.approval"
)
