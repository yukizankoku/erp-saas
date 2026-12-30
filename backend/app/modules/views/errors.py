"""Error saved view (Problem Details; pesan id+en di `app.framework.errors._MESSAGES`)."""

from app.framework.errors import RecordError


class ViewNameConflict(RecordError):
    """Nama sudah dipakai tampilan lain milik user untuk model ini (tanpa beda huruf besar)."""

    code = "view.name_conflict"
    status_code = 409


class ViewLimitReached(RecordError):
    """Batas tampilan per user per model tercapai."""

    code = "view.limit_reached"
    status_code = 409
