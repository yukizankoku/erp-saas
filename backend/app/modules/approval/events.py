"""Jenis notifikasi approval (ADR 0018 §6), didaftarkan ke registry notifikasi saat impor.

Payload hanya nomor/jenis dokumen & nama aktor — tanpa nominal atau isi dokumen. Jenis dokumen
disimpan sebagai kode dan ditampilkan sebagai nama dalam bahasa penerima (#337).
"""

from app.framework.approval import document_name
from app.modules.notifications.events import EventType, events

REQUESTED = "approval.requested"
APPROVED = "approval.approved"
REJECTED = "approval.rejected"
RETURNED = "approval.returned"
COMMENTED = "approval.commented"
CANCELLED = "approval.cancelled"


def _register(key: str, title: tuple[str, str], body: tuple[str, str], *, email: bool) -> None:
    events.register(
        EventType(
            key=key,
            title={"id": title[0], "en": title[1]},
            body={"id": body[0], "en": body[1]},
            default_in_app=True,
            default_email=email,
            names={"document_type": document_name},
        )
    )


_register(
    REQUESTED,
    ("Menunggu persetujuan Anda", "Awaiting your approval"),
    (
        "{actor_name} mengajukan {document_label} ({document_type}) untuk Anda setujui.",
        "{actor_name} submitted {document_label} ({document_type}) for your approval.",
    ),
    email=True,
)
_register(
    APPROVED,
    ("Dokumen disetujui", "Document approved"),
    (
        "{document_label} ({document_type}) telah disetujui.",
        "{document_label} ({document_type}) has been approved.",
    ),
    email=True,
)
_register(
    REJECTED,
    ("Dokumen ditolak", "Document rejected"),
    (
        "{actor_name} menolak {document_label} ({document_type}).",
        "{actor_name} rejected {document_label} ({document_type}).",
    ),
    email=True,
)
_register(
    RETURNED,
    ("Dokumen dikembalikan", "Document returned"),
    (
        "{actor_name} mengembalikan {document_label} ({document_type}) untuk direvisi.",
        "{actor_name} returned {document_label} ({document_type}) for revision.",
    ),
    email=True,
)
_register(
    COMMENTED,
    ("Komentar baru pada persetujuan", "New approval comment"),
    (
        "{actor_name} berkomentar pada {document_label} ({document_type}).",
        "{actor_name} commented on {document_label} ({document_type}).",
    ),
    email=True,
)
_register(
    CANCELLED,
    ("Pengajuan dibatalkan", "Submission cancelled"),
    (
        "{actor_name} membatalkan pengajuan {document_label} ({document_type}). Dokumen kembali "
        "menjadi draf.",
        "{actor_name} cancelled the submission of {document_label} ({document_type}). The document "
        "is a draft again.",
    ),
    email=True,
)
