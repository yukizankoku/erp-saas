"""Format manifest modul (PRD §6.3, ADR 0012 §1). Data beku; validasi ada di `ModuleRegistry`."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MENU_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31}){0,3}$")


@dataclass(frozen=True, slots=True)
class MenuItem:
    """Satu node menu. Daun: `route` + `permission` (aksi `view`) atau `everyone`. Grup: hanya
    `children`."""

    key: str  # unik global, mis. `org.company`
    label: str  # kunci i18n
    order: int = 0
    route: str | None = None
    permission: str | None = None
    # Halaman milik pribadi yang terbuka bagi setiap anggota (rutenya `require_member`), mis. #377.
    everyone: bool = False
    # Kunci model `__ui__`: web membuka halaman daftar + form generik untuk rute ini (ADR 0021 §6).
    model: str | None = None
    children: tuple["MenuItem", ...] = ()

    def walk(self) -> Iterator["MenuItem"]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True, slots=True)
class ModuleManifest:
    key: str
    name: str  # kunci i18n
    version: str
    icon: str
    # Path modul `permissions.py` (mis. `app.modules.org.permissions`); None = tanpa permission.
    permissions: str | None = None
    core: bool = False  # core = selalu aktif, tak bisa dinonaktifkan
    depends_on: tuple[str, ...] = ()
    menu: tuple[MenuItem, ...] = ()
    report_datasets: tuple[str, ...] = ()  # placeholder deklaratif (P2)
    dashboard_widgets: tuple[str, ...] = ()  # placeholder deklaratif (P2)

    def menu_items(self) -> Iterator[MenuItem]:
        for root in self.menu:
            yield from root.walk()
