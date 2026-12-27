"""Registry permission (CORE-IAM-03, ADR 0008 §3). Murni Python, tanpa SQLAlchemy.

Format kode `<modul>.<menu>.<aksi>`. Tiap modul mendeklarasikan menunya di
`modules/<m>/permissions.py` lewat `register_menu(...)`; duplikat / format salah → `ValueError`
saat impor. Tanpa wildcard di database: pola `*` hanya dipakai definisi template (`expand`).
"""

import re
from collections.abc import Iterable

ACTIONS = (
    "view",
    "create",
    "edit",
    "delete",
    "restore",
    "purge",
    "approve",
    "import",
    "export",
    "print",
    "configure",
)
PERMISSION_RE = re.compile(
    r"^[a-z][a-z0-9_]{0,31}\.[a-z][a-z0-9_]{0,31}\." + "(" + "|".join(ACTIONS) + ")$"
)
_SEGMENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class PermissionRegistry:
    def __init__(self) -> None:
        self._codes: dict[str, str] = {}  # kode → label_key menu

    def register_menu(
        self, module: str, menu: str, *, actions: Iterable[str], label_key: str
    ) -> None:
        if not _SEGMENT_RE.fullmatch(module) or not _SEGMENT_RE.fullmatch(menu):
            raise ValueError(f"invalid permission module/menu: {module!r}.{menu!r}")
        new: dict[str, str] = {}
        for action in actions:
            code = f"{module}.{menu}.{action}"
            if action not in ACTIONS or not PERMISSION_RE.fullmatch(code):
                raise ValueError(f"invalid permission code: {code!r}")
            if code in self._codes or code in new:
                raise ValueError(f"duplicate permission code: {code!r}")
            new[code] = label_key
        if not new:
            raise ValueError(f"menu {module}.{menu} declares no actions")
        self._codes.update(new)

    def is_registered(self, code: str) -> bool:
        return code in self._codes

    def codes(self) -> frozenset[str]:
        return frozenset(self._codes)

    def menus(self) -> list[tuple[str, str, str, tuple[str, ...]]]:
        """(modul, menu, label_key, aksi menurut urutan `ACTIONS`), urutan pendaftaran."""
        grouped: dict[tuple[str, str], tuple[str, list[str]]] = {}
        for code, label_key in self._codes.items():
            module, menu, action = code.split(".")
            grouped.setdefault((module, menu), (label_key, []))[1].append(action)
        return [
            (module, menu, label_key, tuple(sorted(actions, key=ACTIONS.index)))
            for (module, menu), (label_key, actions) in grouped.items()
        ]

    def expand(self, pattern: str) -> frozenset[str]:
        """Ekspansi pola 3 segmen (`*` = semua nilai segmen itu) terhadap kode terdaftar."""
        parts = pattern.split(".")
        if len(parts) != 3:
            raise ValueError(f"invalid permission pattern: {pattern!r}")
        return frozenset(
            code
            for code in self._codes
            if all(p == "*" or p == c for p, c in zip(parts, code.split("."), strict=True))
        )


registry = PermissionRegistry()
