"""Registry jenis event notifikasi (deny unknown). Modul domain mendaftarkan jenisnya saat impor.

`title`/`body` = templat per bahasa (`str.format`-style, placeholder dari `payload`; placeholder
yang tak ada → string kosong). Templat adalah kode terpercaya; nilai payload hanya data. Nilai
berupa kode diterjemahkan saat ditampilkan lewat `names`: kunci payload → (kode, bahasa) → nama.
Di email, nilai payload dibersihkan (`clean`) karena bisa diisi pelanggan, kecuali kunci `ours`.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from string import Formatter
from typing import Any

from app.modules.notifications.errors import UnknownEventType

EVENT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31}){1,3}$")
LANGUAGES = ("id", "en")
DEFAULT_LANGUAGE = "id"


@dataclass(frozen=True, slots=True)
class EventType:
    key: str
    title: dict[str, str]
    body: dict[str, str]
    default_in_app: bool = True
    default_email: bool = False
    # Pengecualian jam tenang (mis. keamanan): email tetap dikirim segera.
    bypass_quiet_hours: bool = False
    names: Mapping[str, Callable[[str, str], str]] = field(default_factory=dict)
    # Kunci payload berisi teks kami sendiri, bukan isian pelanggan: utuh di email. Pemanggilnya
    # hanya boleh kode platform, tidak pernah admin tenant.
    ours: frozenset[str] = frozenset()
    # Dikirim platform, bukan akibat tindakan pengguna: emailnya tidak ikut batas harian.
    from_platform: bool = False


class _SafeMap(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return ""


def _format(template: str, payload: dict[str, Any]) -> str:
    values = _SafeMap({k: str(v) for k, v in payload.items()})
    return Formatter().vformat(template, (), values)


class EventRegistry:
    def __init__(self) -> None:
        self._types: dict[str, EventType] = {}

    def register(self, event: EventType) -> None:
        if not EVENT_KEY_RE.fullmatch(event.key):
            raise ValueError(f"invalid notification event key: {event.key!r}")
        if event.key in self._types:
            raise ValueError(f"duplicate notification event key: {event.key!r}")
        for field_name in ("title", "body"):
            if set(getattr(event, field_name)) != set(LANGUAGES):
                raise ValueError(f"{event.key}: {field_name} must define languages {LANGUAGES}")
        self._types[event.key] = event

    def get(self, key: str) -> EventType:
        try:
            return self._types[key]
        except KeyError:
            raise UnknownEventType(key) from None

    def find(self, key: str) -> EventType | None:
        return self._types.get(key)

    def all_keys(self) -> list[str]:
        return sorted(self._types)

    def render(
        self,
        key: str,
        lang: str,
        payload: dict[str, Any],
        *,
        clean: Callable[[str], str] | None = None,
    ) -> tuple[str, str]:
        """(judul, isi) dalam `lang`; jenis yang sudah tak terdaftar → (key, "")."""
        event = self._types.get(key)
        if event is None:
            return key, ""
        language = lang if lang in LANGUAGES else DEFAULT_LANGUAGE
        named = {
            k: name(str(payload[k]), language) for k, name in event.names.items() if k in payload
        }
        payload = payload | named
        if clean is not None:
            payload = {k: v if k in event.ours else clean(str(v)) for k, v in payload.items()}
        return _format(event.title[language], payload), _format(event.body[language], payload)


events = EventRegistry()

events.register(
    EventType(
        key="system.announcement",
        title={"id": "{title}", "en": "{title}"},
        body={"id": "{message}", "en": "{message}"},
        default_in_app=True,
        default_email=True,
        ours=frozenset({"title", "message"}),
        from_platform=True,
    )
)
