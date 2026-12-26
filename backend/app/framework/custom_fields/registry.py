"""Registry model yang boleh diberi field kustom (ADR 0014 §1). Deny-by-default."""

import re
from dataclasses import dataclass
from typing import Any

from app.framework.custom_fields.errors import ModelInvalid

MODEL_KEY_RE = re.compile(
    r"^[a-z][a-z0-9_]{0,31}\.[a-z][a-z0-9_]{0,31}$"
)  # sama dgn `parent_model`


@dataclass(frozen=True, slots=True)
class Customizable:
    key: str
    model: type[Any]
    repository: type[Any]  # subclass `TenantRepository[model]`

    @property
    def has_company(self) -> bool:
        return hasattr(self.model, "company_id")


class CustomizableRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, Customizable] = {}

    def register(self, key: str, model: type[Any], repository: type[Any]) -> None:
        if not MODEL_KEY_RE.fullmatch(key):
            raise ValueError(f"invalid custom field model key {key!r}")
        if getattr(model, "__custom_fields_model__", None) != key:
            raise ValueError(f"{model.__name__}.__custom_fields_model__ must equal {key!r}")
        if getattr(repository, "model", None) is not model:
            raise ValueError("repository.model must be the registered model")
        if key in self._entries:
            raise ValueError(f"custom field model {key!r} is already registered")
        self._entries[key] = Customizable(key, model, repository)

    def is_registered(self, key: str) -> bool:
        return key in self._entries

    def get(self, key: str) -> Customizable | None:
        return self._entries.get(key)

    def require(self, key: str) -> Customizable:
        entry = self._entries.get(key)
        if entry is None:
            raise ModelInvalid()
        return entry

    def entries(self) -> tuple[Customizable, ...]:
        return tuple(self._entries.values())

    def unregister(self, key: str) -> None:  # untuk test
        self._entries.pop(key, None)


customizable = CustomizableRegistry()
