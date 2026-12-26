"""`ValidatedCustomFields`: satu-satunya bentuk `custom_fields` yang diterima repository (§8)."""

from collections.abc import Mapping
from typing import Any, NoReturn, Self


class ValidatedCustomFields(dict[str, Any]):
    """Mapping beku hasil `CustomFieldService.prepare_write`.

    Repository menolak dict mentah untuk model ber-`__custom_fields_model__`, sehingga nilai tak
    tervalidasi tidak bisa masuk lewat jalur biasa. `trusted()` hanya untuk service dan test.
    """

    __slots__ = ()

    @classmethod
    def trusted(cls, values: Mapping[str, Any]) -> Self:
        obj = cls()
        dict.update(obj, values)
        return obj

    def _frozen(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise TypeError("ValidatedCustomFields is immutable")

    __setitem__ = __delitem__ = _frozen
    update = setdefault = pop = popitem = clear = _frozen
    __ior__ = _frozen
