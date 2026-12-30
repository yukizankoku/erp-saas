"""Error approval (Problem Details; pesan id+en di `app.framework.errors._MESSAGES`)."""

from app.framework.errors import ProblemError, RecordError


class ApprovalError(RecordError):
    code = "approval.error"
    status_code = 422


def _make(name: str, code: str, status: int, doc: str) -> type[ApprovalError]:
    return type(name, (ApprovalError,), {"code": code, "status_code": status, "__doc__": doc})


VersionImmutable = _make("VersionImmutable", "approval.version_immutable", 409, "Versi terbit.")
StaleLevel = _make("StaleLevel", "approval.stale_level", 409, "expected_level != current_level.")
NotPending = _make("NotPending", "approval.not_pending", 409, "Request sudah diputuskan.")
IdempotencyMismatch = _make(
    "IdempotencyMismatch", "approval.idempotency_mismatch", 409, "Kunci sama, payload beda."
)
NotApprover = _make("NotApprover", "approval.not_approver", 403, "Bukan approver sah.")
SelfApproval = _make("SelfApproval", "approval.self_approval", 403, "Self-approval/empat mata.")
ReasonRequired = _make("ReasonRequired", "approval.reason_required", 422, "Alasan wajib.")
CommentInvalid = _make("CommentInvalid", "approval.comment_invalid", 422, "Komentar tak valid.")
ApproverTypeUnavailable = _make(
    "ApproverTypeUnavailable", "approval.approver_type_unavailable", 422, "Tanpa resolver."
)
FlowInvalid = _make("FlowInvalid", "approval.flow_invalid", 422, "Definisi alur tak valid.")
FlowExists = _make("FlowExists", "approval.flow_exists", 409, "Jenis dokumen sudah punya alur.")
PositionTaken = _make("PositionTaken", "approval.position_taken", 409, "Urutan sudah dipakai.")
ConditionInvalid = _make(
    "ConditionInvalid", "approval.condition_invalid", 422, "Kondisi cabang tak valid."
)
ConditionRestricted = _make(
    "ConditionRestricted", "approval.condition_restricted", 422, "Field kustom dibatasi role."
)
DocumentTypeUnknown = _make(
    "DocumentTypeUnknown", "approval.document_type_unknown", 422, "Jenis dokumen tak terdaftar."
)
NoRoute = _make("NoRoute", "approval.no_route", 422, "Flow ada tetapi tak ada jalur cocok.")
NotSubmittable = _make(
    "NotSubmittable", "approval.not_submittable", 409, "Status tak bisa diajukan."
)

__all__ = [
    "ApprovalError",
    "ApproverTypeUnavailable",
    "CommentInvalid",
    "ConditionInvalid",
    "ConditionRestricted",
    "DocumentTypeUnknown",
    "FlowExists",
    "FlowInvalid",
    "IdempotencyMismatch",
    "NoRoute",
    "NotApprover",
    "NotPending",
    "NotSubmittable",
    "PositionTaken",
    "ProblemError",
    "ReasonRequired",
    "SelfApproval",
    "StaleLevel",
    "VersionImmutable",
]
