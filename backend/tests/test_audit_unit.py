"""Unit test audit trail tanpa database (CORE-AUD-01/02/04; ADR 0010)."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import attributes

import app.main  # noqa: F401  # memuat semua model
from app.core.iam.registry import registry
from app.core.ids import uuid7
from app.core.ports.entitlements import Entitlements
from app.framework.audit.context import (
    MAX_USER_AGENT,
    AuditContext,
    audit_context,
    get_audit_context,
)
from app.framework.audit.middleware import AuditContextMiddleware
from app.framework.audit.models import ACTIONS, AuditLog
from app.framework.audit.recorder import diff, snapshot
from app.framework.audit.redaction import REDACTED, audit_value, is_sensitive_name, to_jsonable
from app.framework.recycle import record_models
from app.modules import registry as _registry  # noqa: F401
from app.modules.audit.permissions import AUDIT_VIEW
from app.modules.audit.services import (
    InvalidCursor,
    decode_cursor,
    encode_cursor,
    retention_cutoff,
)
from tests.integration.models import AuditProbe


class Color(Enum):
    RED = "red"


@pytest.mark.parametrize(
    "name",
    [
        "password", "password_hash", "new_password", "secret", "client_secret", "api_secret",
        "token", "access_token", "refresh_token_hash", "totp_secret", "secret_enc",
        "recovery_codes", "code_hash", "pending_secret_enc", "private_key", "api_key", "apikey",
        "card_cvv", "pin", "encrypted_value", "value_encrypted", "otp",
    ],
)  # fmt: skip
def test_sensitive_names_are_redacted(name: str) -> None:
    assert is_sensitive_name(name)
    assert audit_value(name, "hunter2") == REDACTED


@pytest.mark.parametrize("name", ["name", "status", "email", "amount", "description", "company_id"])
def test_ordinary_names_are_kept(name: str) -> None:
    assert not is_sensitive_name(name)
    assert audit_value(name, "v") == "v"


def test_none_stays_none_and_model_redact_set_wins() -> None:
    assert audit_value("password", None) is None
    assert audit_value("memo", "x", redact=frozenset({"memo"})) == REDACTED


def test_to_jsonable_serializes_safely() -> None:
    uid = uuid7()
    out = to_jsonable(
        {
            "u": uid,
            "d": Decimal("12.3400"),
            "date": date(2026, 12, 5),
            "dt": datetime(2026, 12, 5, 1, 2, tzinfo=UTC),
            "e": Color.RED,
            "f": float("nan"),
            "b": b"\x00secret",
            "set": {2, 1},
            "nested": {"api_token": "x", "ok": [1, {"password": "p"}]},
            "long": "x" * 5000,
        }
    )
    assert out["u"] == str(uid) and out["d"] == "12.3400" and out["date"] == "2026-12-05"
    assert out["dt"].startswith("2026-12-05T01:02") and out["e"] == "red"
    assert out["f"] == "nan" and out["b"] == REDACTED and out["set"] == [1, 2]
    assert out["nested"] == {"api_token": REDACTED, "ok": [1, {"password": REDACTED}]}
    assert len(out["long"]) < 2100 and out["long"].endswith("[truncated]")


def test_to_jsonable_limits_depth() -> None:
    deep: dict[str, Any] = {}
    cur = deep
    for _ in range(20):
        cur["a"] = {}
        cur = cur["a"]
    assert "[truncated]" in str(to_jsonable(deep))


def _loaded_probe(**values: Any) -> AuditProbe:
    """Instans 'termuat dari DB' (history atribut bekerja tanpa database)."""
    probe = AuditProbe()
    for key, value in {"id": uuid7(), "tenant_id": uuid7(), "name": "a", **values}.items():
        attributes.set_committed_value(probe, key, value)
    return probe


def test_diff_contains_only_changed_fields_with_old_new() -> None:
    probe = _loaded_probe(status="draft", amount=Decimal("1.0000"))
    probe.name = "b"
    probe.amount = Decimal("2.5000")
    probe.updated_by = uuid7()  # kolom noise tidak ikut
    assert diff(probe) == {
        "name": {"old": "a", "new": "b"},
        "amount": {"old": "1.0000", "new": "2.5000"},
    }


def test_diff_ignores_assignment_of_same_value() -> None:
    probe = _loaded_probe()
    probe.name = "a"
    assert diff(probe) == {}


def test_diff_redacts_sensitive_changes_without_values() -> None:
    probe = _loaded_probe(password_hash="old-hash", memo="m1", internal_note="n1")
    probe.password_hash = "new-hash"
    probe.memo = "m2"
    probe.internal_note = "n2"
    out = diff(probe)
    assert out == {
        "password_hash": {"old": REDACTED, "new": REDACTED},
        "memo": {"old": REDACTED, "new": REDACTED},
    }  # internal_note dikecualikan model
    assert "hash" not in str(out).replace("password_hash", "")


def test_custom_fields_hide_personal_values_but_show_that_they_changed() -> None:
    hidden = {"nik", "npwp", "phone"}

    def personal(_: object) -> frozenset[str]:
        return frozenset(hidden)

    old = {"nik": "3173", "npwp": "01.2", "size": "S", "api_token": "a"}
    probe = _loaded_probe(custom_fields=old)
    # `npwp` dan `api_token` tidak berubah: hilang dari kedua sisi, bukan tampak seperti berubah.
    probe.custom_fields = {**old, "nik": "3174", "phone": "0812", "size": "M"}
    out = diff(probe, personal)
    assert out == {
        "custom_fields": {
            "old": {"nik": REDACTED, "size": "S"},
            "new": {"nik": REDACTED, "phone": REDACTED, "size": "M"},
        }
    }
    probe = _loaded_probe(custom_fields=old)  # hanya nilai tersamar yang berubah: tetap tercatat
    probe.custom_fields = {**old, "nik": "3175"}
    change = {"old": {"nik": REDACTED, "size": "S"}, "new": {"nik": REDACTED, "size": "S"}}
    assert diff(probe, personal) == {"custom_fields": change}
    probe = _loaded_probe(custom_fields=old)
    probe.custom_fields = dict(old)
    assert diff(probe, personal) == {}
    probe = _loaded_probe(custom_fields=old)
    probe.custom_fields = {"size": "S"}  # dikosongkan
    assert diff(probe, personal)["custom_fields"]["new"] == {"size": "S"}
    assert snapshot(probe, personal)["custom_fields"] == {"size": "S"}
    probe = _loaded_probe(custom_fields={"nik": {"amount": "1"}, "size": "S"})
    assert snapshot(probe, personal)["custom_fields"] == {"nik": REDACTED, "size": "S"}


def test_diff_omits_old_when_unknown() -> None:
    probe = AuditProbe()
    attributes.set_committed_value(probe, "id", uuid7())
    probe.name = "x"  # tak pernah dimuat → nilai lama tak diketahui
    assert diff(probe)["name"].get("old", "absent") in ("absent", None)


def test_snapshot_skips_noise_none_and_redacts() -> None:
    probe = _loaded_probe(
        status="draft", password_hash="h", api_token="t", internal_note="n", custom_fields={}
    )
    probe.version = 3
    probe.created_by = uuid7()
    snap = snapshot(probe)
    assert snap == {
        "name": "a",
        "status": "draft",
        "password_hash": REDACTED,
        "api_token": REDACTED,
    }


def test_audit_context_defaults_and_scoping() -> None:
    assert get_audit_context() == AuditContext(source="system")
    actor = uuid7()
    with audit_context(actor_user_id=actor, ip="1.2.3.4", user_agent="u" * 900, source="api"):
        ctx = get_audit_context()
        assert ctx.actor_user_id == actor and ctx.ip == "1.2.3.4" and ctx.source == "api"
        assert ctx.user_agent is not None and len(ctx.user_agent) == MAX_USER_AGENT
        with audit_context(source="import"):  # mewarisi sisanya
            assert get_audit_context().source == "import" and get_audit_context().ip == "1.2.3.4"
    assert get_audit_context().source == "system"


def test_audit_context_rejects_unknown_source() -> None:
    with pytest.raises(ValueError):
        AuditContext(source="hacker")


async def test_middleware_sets_context_for_http_only() -> None:
    seen: list[AuditContext] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.append(get_audit_context())

    mw = AuditContextMiddleware(app, ip_resolver=lambda request: "9.9.9.9")  # type: ignore[arg-type]
    headers = [(b"user-agent", b"UA/1"), (b"x-request-id", b"req-123")]
    await mw({"type": "http", "headers": headers, "method": "GET", "path": "/"}, None, None)  # type: ignore[arg-type]
    bad = [(b"x-request-id", b"bad id\n<script>")]
    await mw({"type": "http", "headers": bad, "method": "GET", "path": "/"}, None, None)  # type: ignore[arg-type]
    await mw({"type": "lifespan"}, None, None)  # type: ignore[arg-type]
    assert (seen[0].ip, seen[0].user_agent, seen[0].source, seen[0].request_id) == (
        "9.9.9.9",
        "UA/1",
        "api",
        "req-123",
    )
    assert seen[1].request_id is not None and len(seen[1].request_id) == 32  # dibuat server
    assert seen[2].source == "system"  # non-HTTP tidak disentuh
    assert get_audit_context().source == "system"  # direset setelah request


def test_cursor_roundtrip_and_rejects_garbage() -> None:
    ts, ident = datetime(2026, 12, 5, 3, 4, 5, 678, tzinfo=UTC), uuid7()
    assert decode_cursor(encode_cursor(ts, ident)) == (ts, ident)
    for bad in ("", "!!!", "bm9wZQ", encode_cursor(ts, ident)[:-6]):
        with pytest.raises(InvalidCursor):
            decode_cursor(bad)


def test_permission_registered_and_no_mutation_permission() -> None:
    assert AUDIT_VIEW == "core.audit.view" and registry.is_registered(AUDIT_VIEW)
    assert not [c for c in registry.codes() if c.startswith("core.audit.") and c != AUDIT_VIEW]


def test_model_declares_partitioning_and_allowlist() -> None:
    assert AuditLog.__table__.dialect_options["postgresql"]["partition_by"] == "RANGE (occurred_at)"
    assert {"create", "update", "delete", "restore", "login_failed", "export"} <= set(ACTIONS)
    assert isinstance(uuid7(), UUID)


def test_sanitize_ip_strips_scope_and_caps_length() -> None:
    from app.framework.audit.context import MAX_IP, sanitize_ip

    assert sanitize_ip("fe80::1%eth0") == "fe80::1"
    assert sanitize_ip("%eth0") is None and sanitize_ip("") is None and sanitize_ip(None) is None
    assert sanitize_ip("1.2.3.4") == "1.2.3.4"
    assert len(sanitize_ip("a" * 500) or "") == MAX_IP
    with audit_context(ip="fe80::abcd%en0"):
        assert get_audit_context().ip == "fe80::abcd"
    assert AuditContext(ip="x" * 100).ip == "x" * MAX_IP


def test_collect_rows_skips_only_the_unmapped_object(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from sqlalchemy.orm.exc import UnmappedInstanceError

    from app.framework.audit import recorder

    good, bad = _loaded_probe(name="good"), _loaded_probe(name="bad")
    real = recorder.snapshot

    def flaky(entity: Any, *_: Any) -> dict[str, Any]:
        if entity is bad:
            raise UnmappedInstanceError(entity)
        return real(entity)

    monkeypatch.setattr(recorder, "snapshot", flaky)
    session = SimpleNamespace(new=[bad, good], dirty=[], deleted=[])
    rows = recorder.collect_rows(session)  # type: ignore[arg-type]
    assert [r["entity_id"] for r in rows] == [good.id]


class _Limit:
    def __init__(self, days: int | None) -> None:
        self.days = days

    async def limit(self, key: str) -> int | None:
        assert key == "audit_retention_days"
        return self.days


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (90, datetime(2027, 1, 1, tzinfo=UTC) - timedelta(days=90)),
        (None, None),
        (10**9, None),
        (0, datetime(9000, 1, 1, tzinfo=UTC)),
    ],
)
async def test_retention_cutoff(days: int | None, expected: datetime | None) -> None:
    entitlements = cast(Entitlements, _Limit(days))
    now = datetime(2027, 1, 1, tzinfo=UTC)
    assert await retention_cutoff(entitlements, now=now) == expected


def test_redaction_lists_name_real_columns() -> None:
    """Salah ketik di `__audit_redact__`/`__audit_personal__` = nilainya tercatat."""
    for name, model in record_models().items():
        columns = {a.key for a in sa_inspect(model).column_attrs}
        for attr in ("__audit_redact__", "__audit_personal__", "__audit_exclude__"):
            assert set(getattr(model, attr, ())) <= columns, (name, attr)
