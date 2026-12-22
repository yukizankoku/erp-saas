"""Log terstruktur (PRD §10.6): formatter JSON stdlib dengan `request_id` & `tenant_id`.

Keduanya dibaca dari contextvar yang sudah ada (`AuditContext`, `TenantContext`) — tanpa query.
Hanya kunci `extra` dalam `_EXTRA_KEYS` yang dikeluarkan; isi `record.__dict__` lain diabaikan.
"""

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any, TextIO

from app.core.config import Settings
from app.core.tenancy.context import get_context
from app.framework.audit.context import get_audit_context
from app.framework.audit.middleware import EXC_REQUEST_ID_ATTR

_EXTRA_KEYS = ("event", "audit_action", "tenant_id")  # extra menimpa nilai contextvar
# Baris DETAIL PostgreSQL dapat memuat nilai baris (mis. email). Parameter SQL: `hide_parameters`.
_DB_DETAIL_RE = re.compile(r"DETAIL:.*")
_TEXT_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        tenant = get_context()
        data: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": get_audit_context().request_id,
            "tenant_id": str(tenant.tenant_id) if tenant else None,
            "event": None,
        }
        for key in _EXTRA_KEYS:
            if key in record.__dict__:
                data[key] = record.__dict__[key]
        if record.exc_info and record.exc_info[0] is not None:
            if data["request_id"] is None:  # traceback 500 dari uvicorn, di luar konteks request
                data["request_id"] = getattr(record.exc_info[1], EXC_REQUEST_ID_ATTR, None)
            data["exc_type"] = record.exc_info[0].__name__
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str)

    def formatException(self, ei: Any) -> str:  # typeshed: _SysExcInfoType (privat)
        return _redact(super().formatException(ei))


class TextFormatter(logging.Formatter):
    def formatException(self, ei: Any) -> str:  # typeshed: _SysExcInfoType (privat)
        return _redact(super().formatException(ei))


def _redact(text: str) -> str:
    return _DB_DETAIL_RE.sub("DETAIL: [redacted]", text)


class _AppHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Selalu menulis ke `sys.stderr` saat ini (pytest/reloader dapat menggantinya)."""

    @property
    def stream(self) -> TextIO:
        return sys.stderr

    @stream.setter
    def stream(self, value: TextIO) -> None:
        pass


def configure_logging(settings: Settings) -> None:
    """Pasang satu handler di root; aman dipanggil berulang."""
    root = logging.getLogger()
    handler = next((h for h in root.handlers if isinstance(h, _AppHandler)), None)
    if handler is None:
        handler = _AppHandler()
        root.addHandler(handler)
    handler.setFormatter(
        JsonFormatter() if settings.log_format == "json" else TextFormatter(_TEXT_FORMAT)
    )
    # uvicorn memasang handler teks sendiri (propagate=False) → traceback 500 lolos dari redaksi
    # & request_id. Alihkan ke root. Access log (IP klien + query) dimatikan: data pribadi (§10.6).
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    if root.level == logging.WARNING:  # bawaan Python; level yang sengaja diatur tidak diubah
        root.setLevel(logging.INFO)
        logging.getLogger("httpx").setLevel(logging.WARNING)  # INFO-nya memuat URL keluar
