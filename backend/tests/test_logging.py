"""Log JSON terstruktur & request id (#154, PRD §10.6)."""

import json
import logging
import re
import sys
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.core.logging import JsonFormatter, TextFormatter, configure_logging
from app.core.tenancy.context import tenant_context
from app.framework.audit.context import audit_context
from app.main import create_app


def _record(**extra: object) -> logging.LogRecord:
    record = logging.LogRecord("app.x", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    record.__dict__.update(extra)
    return record


def test_json_formatter_context_and_extra_whitelist() -> None:
    tenant_id = uuid4()
    record = _record(event="e.x", audit_action="logout", email="a@b.co")
    with audit_context(request_id="req-1", ip="10.0.0.1"), tenant_context(tenant_id):
        data = json.loads(JsonFormatter().format(record))
    assert data.pop("ts").endswith("+00:00")
    assert data == {
        "level": "INFO",
        "logger": "app.x",
        "msg": "hello world",
        "request_id": "req-1",
        "tenant_id": str(tenant_id),
        "event": "e.x",
        "audit_action": "logout",
    }
    outside = json.loads(JsonFormatter().format(_record()))
    assert (outside["request_id"], outside["tenant_id"], outside["event"]) == (None, None, None)


def test_json_formatter_exception_is_single_line_without_db_detail() -> None:
    try:
        raise ValueError("duplicate\nDETAIL:  Key (email)=(a@b.co) already exists.")
    except ValueError:
        record = _record()
        record.exc_info = sys.exc_info()
    line = JsonFormatter().format(record)
    assert "\n" not in line
    assert "DETAIL: [redacted]" in json.loads(line)["exc"].splitlines()[-1]
    assert json.loads(line)["exc_type"] == "ValueError"


def test_text_formatter_redacts_db_detail() -> None:
    try:
        raise ValueError("duplicate\nDETAIL:  Key (email)=(a@b.co) already exists.")
    except ValueError:
        record = _record()
        record.exc_info = sys.exc_info()
    out = TextFormatter("%(message)s").format(record)
    assert "a@b.co" not in out
    assert "DETAIL: [redacted]" in out


def test_configure_logging_routes_uvicorn_to_root() -> None:
    noisy = logging.getLogger("uvicorn.error")
    noisy.addHandler(logging.NullHandler())
    noisy.propagate = False
    configure_logging(Settings(log_format="json"))
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        assert logging.getLogger(name).handlers == []
        assert logging.getLogger(name).propagate is True
    assert not logging.getLogger("uvicorn.access").isEnabledFor(logging.INFO)


def test_configure_logging_is_idempotent(capsys: pytest.CaptureFixture[str]) -> None:
    root = logging.getLogger()
    for fmt in ("text", "json", "json"):
        configure_logging(Settings(log_format=fmt))
    before = len(root.handlers)
    configure_logging(Settings(log_format="json"))
    assert len(root.handlers) == before
    logging.getLogger("test.idempotent").warning("once")
    lines = [line for line in capsys.readouterr().err.splitlines() if "once" in line]
    assert [json.loads(line)["msg"] for line in lines] == ["once"]


@pytest.mark.parametrize(
    ("sent", "kept"),
    [("abc.DEF_1-2", True), ("a" * 64, True), ("a" * 65, False), ("bad id!", False), (None, False)],
)
async def test_request_id_header(sent: str | None, kept: bool) -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        headers = {"X-Request-ID": sent} if sent else {}
        response = await client.get("/api/v1/health", headers=headers)
    got = response.headers["x-request-id"]
    assert got == sent if kept else re.fullmatch(r"[0-9a-f]{32}", got)


async def test_request_id_on_unhandled_error_and_in_log_context() -> None:
    app = create_app()
    seen: list[str] = []

    @app.get("/boom")
    async def boom() -> None:
        seen.append(json.loads(JsonFormatter().format(_record()))["request_id"])
        raise RuntimeError("boom")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/boom", headers={"X-Request-ID": "req-500"})
    assert (response.status_code, response.headers["x-request-id"], seen) == (
        500,
        "req-500",
        ["req-500"],
    )


async def test_unhandled_error_traceback_log_keeps_request_id() -> None:
    """uvicorn melog traceback 500 setelah konteks request ditutup (temuan QA #155)."""
    app = create_app()

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with pytest.raises(RuntimeError) as caught:
            await client.get("/boom", headers={"X-Request-ID": "req-uv"})
    record = _record()
    record.exc_info = (RuntimeError, caught.value, caught.value.__traceback__)
    assert json.loads(JsonFormatter().format(record))["request_id"] == "req-uv"
