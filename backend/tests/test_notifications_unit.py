"""Unit notifikasi: jam tenang, registry event, render templat, schema (tanpa DB)."""

import json
from datetime import UTC, datetime, time
from pathlib import Path

import pytest
from pydantic import ValidationError

import app.main  # noqa: F401  # memuat semua modul
from app.core.config import Settings
from app.core.plain_name import plain_name
from app.framework.approval import document_name, spec_of
from app.framework.recycle import record_models
from app.modules.notifications.errors import UnknownEventType
from app.modules.notifications.events import EventRegistry, EventType, events
from app.modules.notifications.jobs import render_notification_email
from app.modules.notifications.quiet_hours import DEFAULT_TIMEZONE, quiet_hours_end
from app.modules.notifications.schemas import QuietHoursModel
from app.modules.notifications.service import InvalidNotification, validate_link

ROOT = Path(__file__).parents[2]
JKT = "Asia/Jakarta"  # UTC+7 tanpa DST


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def test_default_timezone_is_documented_jakarta() -> None:
    assert DEFAULT_TIMEZONE == "Asia/Jakarta"


def test_overnight_window_before_midnight_ends_next_morning() -> None:
    # 23:00 WIB (16:00 UTC) -> berakhir 07:00 WIB esok = 00:00 UTC hari berikutnya.
    assert quiet_hours_end(utc(9, 16), time(22), time(7), JKT) == utc(10, 0)


def test_overnight_window_after_midnight_ends_same_morning() -> None:
    # 02:00 WIB (19:00 UTC hari sebelumnya) -> berakhir 07:00 WIB hari itu (00:00 UTC).
    assert quiet_hours_end(utc(9, 19), time(22), time(7), JKT) == utc(10, 0)


def test_outside_window_returns_none() -> None:
    assert quiet_hours_end(utc(9, 5), time(22), time(7), JKT) is None  # 12:00 WIB
    assert quiet_hours_end(utc(9, 0), time(22), time(7), JKT) is None  # 07:00 WIB tepat = di luar


def test_window_start_boundary_is_inside() -> None:
    assert quiet_hours_end(utc(9, 15), time(22), time(7), JKT) == utc(10, 0)  # 22:00 WIB tepat


def test_same_day_window() -> None:
    # 12:00-13:00 WIB; sekarang 12:30 WIB (05:30 UTC).
    assert quiet_hours_end(utc(9, 5, 30), time(12), time(13), JKT) == utc(9, 6)
    assert quiet_hours_end(utc(9, 7), time(12), time(13), JKT) is None


def test_no_window_when_unset_or_equal() -> None:
    assert quiet_hours_end(utc(9, 16), None, None, JKT) is None
    assert quiet_hours_end(utc(9, 16), time(8), time(8), JKT) is None


def test_other_timezone_is_respected() -> None:
    # New York (UTC-5 pada Desember): 22:30 lokal = 03:30 UTC; berakhir 07:00 lokal = 12:00 UTC.
    assert quiet_hours_end(utc(10, 3, 30), time(22), time(7), "America/New_York") == utc(10, 12)


def test_registry_denies_unknown_and_validates_keys() -> None:
    with pytest.raises(UnknownEventType):
        events.get("tidak.ada")
    registry = EventRegistry()
    text = {"id": "a", "en": "a"}
    with pytest.raises(ValueError, match="invalid"):
        registry.register(EventType("BadKey", text, text))
    with pytest.raises(ValueError, match="languages"):
        registry.register(EventType("x.y", {"id": "a"}, text))
    registry.register(EventType("x.y", text, text))
    with pytest.raises(ValueError, match="duplicate"):
        registry.register(EventType("x.y", text, text))


def test_render_uses_language_and_tolerates_missing_placeholders() -> None:
    registry = EventRegistry()
    registry.register(
        EventType(
            "sls.order_paid", {"id": "Lunas {no}", "en": "Paid {no}"}, {"id": "", "en": "{x}"}
        )
    )
    assert registry.render("sls.order_paid", "id", {"no": "SO-1"}) == ("Lunas SO-1", "")
    assert registry.render("sls.order_paid", "en", {"no": "SO-1"}) == ("Paid SO-1", "")
    assert (
        registry.render("sls.order_paid", "fr", {"no": "1"})[0] == "Lunas 1"
    )  # bahasa tak dikenal
    assert registry.render("gone.event", "id", {}) == ("gone.event", "")


def test_link_must_be_relative_app_path() -> None:
    validate_link(None)
    validate_link("/sales/orders/1")
    for bad in ("https://evil.example", "//evil.example", "orders/1", "/a\r\nb", "/a\\b"):
        with pytest.raises(InvalidNotification):
            validate_link(bad)


def test_email_template_renders_subject_and_link() -> None:
    settings = Settings(app_name="App", web_base_url="https://app.example/")
    msg = render_notification_email(
        settings, "u@example.com", {"title": "Halo\r\nX", "body": "Isi", "link": "/inbox"}
    )
    assert msg.to == ("u@example.com",)
    assert "\n" not in msg.subject and msg.subject.startswith("[App]")
    assert msg.text.endswith("https://app.example/inbox")


def test_quiet_hours_schema_validation() -> None:
    ok = QuietHoursModel(start=time(22), end=time(7), timezone=JKT)
    assert (ok.start, ok.end) == (time(22), time(7))
    assert QuietHoursModel().start is None
    for bad in (
        {"start": "22:00"},  # tanpa end
        {"start": "22:00", "end": "07:00", "timezone": "Mars/Olympus"},
        {"start": "22:00", "end": "07:00", "timezone": "../etc/passwd"},
        {"start": "22:00+07:00", "end": "07:00"},
        {"unknown": 1},
    ):
        with pytest.raises(ValidationError):
            QuietHoursModel(**bad)


# ------------------------------------------------------------------ repository per-owner (ADR 0017)
def test_repositories_block_generic_methods_and_require_owner() -> None:
    import asyncio
    import inspect
    from pathlib import Path
    from uuid import uuid4

    from app.modules.notifications import repositories as repos

    own_methods = {
        repos.NotificationRepository: ("get_owned", "list_owned", "count_unread", "mark_all_read"),
        repos.PreferenceRepository: ("for_users",),
        repos.SettingsRepository: ("for_users",),
    }
    for cls, names in own_methods.items():
        repo = cls(None)  # type: ignore[arg-type]
        for name in names:  # setiap metode publik wajib menerima user_id / user_ids
            params = inspect.signature(getattr(cls, name)).parameters
            assert {"user_id", "user_ids"} & set(params), (cls.__name__, name)
        blocked = [
            repo.get(uuid4()),
            repo.list(),
            repo.update(uuid4(), {}, expected_version=1),
            repo.soft_delete(uuid4(), expected_version=1),
        ]
        if cls is repos.NotificationRepository:
            blocked.append(repo.create({}))
        for coro in blocked:
            with pytest.raises(NotImplementedError):
                asyncio.run(coro)
    # Tidak ada metode publik lain yang tak dikenal (mencegah metode tanpa user_id menyelinap).
    public = {n for n in vars(repos.NotificationRepository) if not n.startswith("_")}
    assert public == {"model", "get_owned", "list_owned", "count_unread", "mark_all_read"}

    # Meta: query model notifikasi hanya boleh ada di repositories.py.
    import re

    root = Path(repos.__file__).parent
    pattern = re.compile(r"(select|update|delete)\(\s*(sa\.)?(Notification)\b")
    for path in root.glob("*.py"):
        if path.name != "repositories.py":
            assert not pattern.search(path.read_text()), path.name


def test_email_subject_strips_all_control_characters() -> None:
    settings = Settings(app_name="App", web_base_url="https://app.example")
    msg = render_notification_email(
        settings, "u@example.com", {"title": "a\x00b\tc\x1bd\r\ne", "body": "x"}
    )
    assert not any(ord(c) < 32 or ord(c) == 127 for c in msg.subject)


def test_invalid_stored_timezone_falls_back_to_default() -> None:
    assert quiet_hours_end(utc(9, 16), time(22), time(7), "Bukan/Zona") == utc(10, 0)


def test_approval_texts_name_the_kind_of_document() -> None:
    payload = {"actor_name": "Rina", "document_label": "C1", "document_type": "contacts.contact"}
    keys = [key for key in events.all_keys() if key.startswith("approval.")]
    assert len(keys) == 6
    for key in keys:
        assert "C1 (Kontak)" in events.render(key, "id", payload)[1]
        assert "C1 (Contact)" in events.render(key, "en", payload)[1]
        unknown = payload | {"document_type": "sales.lama"}  # modulnya sudah tidak ada
        assert "C1 (sales.lama)" in events.render(key, "id", unknown)[1]


def test_customer_values_are_cleaned_for_email_unless_marked_ours() -> None:
    payload = {"actor_name": "a.example", "document_label": "", "document_type": "contacts.contact"}
    body = events.render("approval.rejected", "en", payload, clean=plain_name)[1]
    assert body == "a. example rejected - (Contact)."
    unknown = payload | {"document_type": "contacts.contact2"}  # kode tanpa nama juga bisa jadi URL
    assert (
        "(contacts. contact2)"
        in events.render("approval.rejected", "en", unknown, clean=plain_name)[1]
    )
    assert "a.example" in events.render("approval.rejected", "en", payload)[1]  # di aplikasi: utuh
    ours = {"title": "Baru", "message": "Baca https://app.example/x\nTerima kasih. " * 4}
    assert events.render("system.announcement", "id", ours, clean=plain_name)[1] == ours["message"]
    assert [key for key in events.all_keys() if events.get(key).ours] == ["system.announcement"]


def test_document_names_match_the_web_catalog() -> None:
    specs = [spec for model in record_models().values() if (spec := spec_of(model))]
    assert [spec for spec in specs if spec.document_type == "contacts.contact"]
    for lang in ("id", "en"):
        raw = (ROOT / f"packages/i18n/src/locales/{lang}.json").read_text("utf-8")
        catalog = json.loads(raw)
        for spec in specs:
            if spec.document_type.startswith("test."):
                continue
            expected = catalog[f"model.{spec.document_type}"]
            assert document_name(spec.document_type, lang) == expected
