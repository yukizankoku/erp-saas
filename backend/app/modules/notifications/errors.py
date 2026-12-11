"""Error notifikasi (Problem Details; pesan id+en di `app.framework.errors._MESSAGES`)."""

from app.framework.errors import RecordError


class UnknownEventType(RecordError):
    """Jenis event tidak terdaftar di registry (deny unknown)."""

    code = "notification.event_unknown"
    status_code = 422

    def __init__(self, event_type: str = "") -> None:
        super().__init__(f"unknown notification event type: {event_type[:64]!r}")
