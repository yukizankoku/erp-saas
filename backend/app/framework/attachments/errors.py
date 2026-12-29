"""Error lampiran (Problem Details; pesan id/en di `app.framework.errors._MESSAGES`)."""

from app.framework.errors import ProblemError


class AttachmentError(ProblemError):
    code = "attachment.error"
    status_code = 400


class ParentForbidden(AttachmentError):
    """Model induk tak terdaftar (deny-by-default) atau pengguna tak berhak atas induk."""

    code = "attachment.parent_forbidden"
    status_code = 403


class FileTooLarge(AttachmentError):
    code = "attachment.too_large"
    status_code = 413


class PendingLimitExceeded(AttachmentError):
    """Unggahan `pending` pengguna ini sudah memesan terlalu banyak kuota tenant (#213)."""

    code = "attachment.pending_limit"
    status_code = 409


class UploadRateLimited(AttachmentError):
    """Terlalu banyak tiket unggah diminta pengguna ini dalam semenit terakhir (#229)."""

    code = "attachment.rate_limited"
    status_code = 429
    retry_after = 60


class TypeNotAllowed(AttachmentError):
    code = "attachment.type_not_allowed"
    status_code = 422


class AttachmentRejected(AttachmentError):
    code = "attachment.rejected"
    status_code = 422


class ParentApproved(AttachmentError):
    """Berkas bagian dari data yang sudah disetujui: tidak bisa dihapus (#319)."""

    code = "attachment.parent_approved"
    status_code = 409


class NotPending(AttachmentError):
    """Objek belum ada di storage, unggahan kedaluwarsa, atau status bukan `pending`."""

    code = "attachment.not_pending"
    status_code = 409
