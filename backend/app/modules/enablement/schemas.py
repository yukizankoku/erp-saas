"""Schema HTTP aktivasi modul & menu (ADR 0012 Addendum B). Bentuk menu = `MenuNode` web."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.modules.enablement.service import MenuNode


class MenuNodeRead(BaseModel):
    """Padanan `MenuNode` di `web/src/shell/menu.ts` (`label` = kunci i18n)."""

    key: str
    label: str
    module: str
    icon: str
    order: int
    route: str | None
    model: str | None = None  # halaman generik (ADR 0021 §6)
    children: list["MenuNodeRead"]

    @classmethod
    def from_node(cls, node: MenuNode) -> "MenuNodeRead":
        return cls(
            key=node.key,
            label=node.label,
            module=node.module,
            icon=node.icon,
            order=node.order,
            route=node.route,
            model=node.model,
            children=[cls.from_node(c) for c in node.children],
        )


class ModuleRead(BaseModel):
    key: str
    name: str  # kunci i18n
    version: str
    icon: str
    core: bool
    depends_on: list[str]
    enabled: bool  # efektif di level tenant
    # Efektif di company aktif (`X-Company-Id`); None bila tidak ada company terpilih.
    company_enabled: bool | None


class ModuleEnabledUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    company_id: UUID | None = None
