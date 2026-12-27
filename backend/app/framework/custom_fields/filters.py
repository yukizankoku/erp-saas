"""Filter field kustom → `custom_fields @> :doc` (dipakai indeks GIN `jsonb_path_ops`, ADR 0014 §6).

Hanya field `filterable` yang terlihat bagi actor; selain itu `custom_field.not_filterable` (identik
untuk key tak dikenal/tersembunyi, tanpa oracle). Operator: `eq` (semua tipe kecuali multi_choice),
`in` (OR beberapa `@>`), `contains` (multi_choice). Rentang dan teks parsial ditunda.
"""

import re
from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy as sa

from app.framework.custom_fields.errors import CustomFieldsInvalid, FieldIssue, NotFilterable
from app.framework.custom_fields.field_types import (
    MAX_MULTI_VALUES,
    FieldSpec,
    ValueIssue,
    normalize_value,
)
from app.framework.custom_fields.visibility import FieldAudience, is_visible

OPERATORS = ("eq", "in", "contains")
MAX_IN_VALUES = 50
_INTEGER = re.compile(r"-?[0-9]{1,19}")


def _from_query(spec: FieldSpec, op: str, raw: str) -> Any:
    """Teks query string → bentuk yang diterima `normalize_value`. `in` = daftar dipisah koma;
    `money` = nominal saja, mata uangnya dari definisi (tanpa mata uang tetap → `currency`)."""

    def one(text: str) -> Any:
        if spec.field_type == "integer":
            if _INTEGER.fullmatch(text) is None:
                raise ValueIssue("type")
            return int(text)
        if spec.field_type == "boolean":
            if text not in ("true", "false"):
                raise ValueIssue("type")
            return text == "true"
        return {"amount": text} if spec.field_type == "money" else text

    return [one(part) for part in raw.split(",")] if op == "in" else one(raw)


def custom_filter_criteria(
    model: Any,
    specs: Mapping[str, FieldSpec],
    audience: FieldAudience,
    filters: Sequence[tuple[str, str, Any]],
    *,
    from_query: bool = False,
) -> sa.ColumnElement[bool]:
    """`filters` = `[(key, op, value)]` (hasil parse `filter[cf.<key>][<op>]`), digabung AND.
    `from_query=True`: nilai masih teks query string dan diubah ke tipe field lebih dulu."""
    column = model.custom_fields
    clauses: list[sa.ColumnElement[bool]] = []
    issues: list[FieldIssue] = []
    for key, op, raw in filters:
        spec = specs.get(key)
        if (
            spec is None
            or not spec.filterable
            or not is_visible(spec, audience)
            or op not in OPERATORS
            or (op == "contains") != (spec.field_type == "multi_choice")
            or (op == "in" and spec.field_type == "multi_choice")
        ):
            raise NotFilterable()
        try:
            if from_query:
                raw = _from_query(spec, op, raw)
            if op == "eq":
                clauses.append(column.contains({key: normalize_value(spec, raw, for_filter=True)}))
            elif op == "in":
                if not isinstance(raw, list | tuple) or not 0 < len(raw) <= MAX_IN_VALUES:
                    raise ValueIssue("type")
                values = [normalize_value(spec, v, for_filter=True) for v in raw]
                clauses.append(sa.or_(*(column.contains({key: v}) for v in values)))
            else:  # contains (multi_choice)
                wanted = [raw] if isinstance(raw, str) else raw
                if not isinstance(wanted, list | tuple) or len(wanted) > MAX_MULTI_VALUES:
                    raise ValueIssue("type")
                clauses.append(
                    column.contains({key: normalize_value(spec, list(wanted), for_filter=True)})
                )
        except ValueIssue as exc:
            issues.append(FieldIssue(key, exc.code))
    if issues:
        raise CustomFieldsInvalid(issues)
    return sa.and_(*clauses) if clauses else sa.true()
