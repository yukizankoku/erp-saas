"""Kondisi cabang approval: JSON terstruktur divalidasi Pydantic (whitelist) + evaluator murni.

ADR 0018 §3. Node: `all` | `any` | `not` | predikat `{field, op, value}`. Tanpa ekspresi bebas.
Nominal selalu `Decimal` dari string/int (float ditolak). Field tak tersedia/NULL pada evaluasi
→ predikat `false` (kecuali `is_empty`); evaluator tidak pernah melempar exception.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
)

from app.modules.approval.errors import ConditionInvalid

MAX_DEPTH = 4
MAX_PREDICATES = 50
MAX_GROUP = 20
MAX_LIST = 100
MAX_CUSTOM_KEY = 64
CUSTOM_PREFIX = "custom."

Op = Literal[
    "eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "between", "is_empty", "contains_any"
]
OPS: frozenset[str] = frozenset(Op.__args__)  # type: ignore[attr-defined]

_NUM_OPS = frozenset({"eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "between", "is_empty"})
_ID_OPS = frozenset({"eq", "ne", "in", "not_in", "is_empty"})
_LIST_OPS = frozenset({"contains_any", "is_empty"})
_LIST_VALUE_OPS = frozenset({"in", "not_in", "between", "contains_any"})

# field -> (tipe, operator yang diizinkan)
FIELD_TYPES: Mapping[str, tuple[str, frozenset[str]]] = {
    "amount": ("decimal", _NUM_OPS),
    "company_id": ("uuid", _ID_OPS),
    "branch_id": ("uuid", _ID_OPS),
    "department_id": ("uuid", _ID_OPS),
    "category_ids": ("uuid_list", _LIST_OPS),
}
_CUSTOM_OPS = _NUM_OPS  # custom.*: string/Decimal/bool literal; ordering hanya bila numerik

Scalar = StrictStr | StrictBool | StrictInt


class Predicate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    field: str = Field(min_length=1, max_length=80)
    op: Op
    value: Scalar | list[Scalar] | None = None


class AllOf(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    all: list["Node"] = Field(min_length=1, max_length=MAX_GROUP)


class AnyOf(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    any: list["Node"] = Field(min_length=1, max_length=MAX_GROUP)


class NotOf(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    not_: "Node" = Field(alias="not")


Node = AllOf | AnyOf | NotOf | Predicate
AllOf.model_rebuild()
AnyOf.model_rebuild()
NotOf.model_rebuild()


def _field_spec(field: str) -> tuple[str, frozenset[str]]:
    if field in FIELD_TYPES:
        return FIELD_TYPES[field]
    if field.startswith(CUSTOM_PREFIX):
        key = field.removeprefix(CUSTOM_PREFIX)
        if 1 <= len(key) <= MAX_CUSTOM_KEY and key.replace("_", "").isalnum():
            return "custom", _CUSTOM_OPS
    raise ConditionInvalid(f"field not allowed: {field[:80]!r}")


def _decimal(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise ConditionInvalid("numeric value must be a string or integer")
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise ConditionInvalid("invalid numeric value") from None
    if not result.is_finite():
        raise ConditionInvalid("invalid numeric value")
    return result


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise ConditionInvalid("id value must be a UUID string")
    try:
        return UUID(value)
    except ValueError:
        raise ConditionInvalid("invalid UUID value") from None


def _check_predicate(p: Predicate) -> None:
    ftype, allowed = _field_spec(p.field)
    if p.op not in allowed:
        raise ConditionInvalid(f"operator {p.op!r} not allowed for {p.field!r}")
    if p.op == "is_empty":
        if p.value is not None:
            raise ConditionInvalid("is_empty takes no value")
        return
    if p.op in _LIST_VALUE_OPS:
        if not isinstance(p.value, list) or not 1 <= len(p.value) <= MAX_LIST:
            raise ConditionInvalid(f"{p.op} needs a list of 1..{MAX_LIST} values")
        if p.op == "between" and len(p.value) != 2:
            raise ConditionInvalid("between needs exactly two values")
        values: list[Any] = list(p.value)
    else:
        if p.value is None or isinstance(p.value, list):
            raise ConditionInvalid(f"{p.op} needs a single value")
        values = [p.value]
    for v in values:
        # NUL tidak bisa disimpan di JSONB PostgreSQL (dulu 500, #190).
        if isinstance(v, str) and "\x00" in v:
            raise ConditionInvalid("text values must not contain NUL characters")
        if ftype == "decimal":
            _decimal(v)
        elif ftype in ("uuid", "uuid_list"):
            _uuid(v)
        elif p.op in ("gt", "gte", "lt", "lte", "between"):
            _decimal(v)  # custom: urutan hanya untuk angka
    if p.op == "between":
        low, high = (_decimal(v) for v in values)
        if low > high:  # syarat yang tak pernah terpenuhi (#190)
            raise ConditionInvalid("between lower bound exceeds upper bound")


def _walk(node: object, depth: int, counter: list[int]) -> None:
    """Pemeriksaan kedalaman/jumlah pada JSON mentah (sebelum Pydantic, anti rekursi dalam)."""
    if depth > MAX_DEPTH:
        raise ConditionInvalid("condition nested too deeply")
    if not isinstance(node, dict):
        raise ConditionInvalid("condition node must be an object")
    for key in ("all", "any"):
        if key in node:
            children = node[key]
            if not isinstance(children, list) or not 1 <= len(children) <= MAX_GROUP:
                raise ConditionInvalid(f"{key} needs 1..{MAX_GROUP} nodes")
            for child in children:
                _walk(child, depth + 1, counter)
            return
    if "not" in node:
        _walk(node["not"], depth + 1, counter)
        return
    counter[0] += 1
    if counter[0] > MAX_PREDICATES:
        raise ConditionInvalid("too many predicates")


def _validate_node(node: Node) -> None:
    if isinstance(node, AllOf):
        for child in node.all:
            _validate_node(child)
    elif isinstance(node, AnyOf):
        for child in node.any:
            _validate_node(child)
    elif isinstance(node, NotOf):
        _validate_node(node.not_)
    else:
        _check_predicate(node)


def _dump(node: Node) -> dict[str, Any]:
    if isinstance(node, AllOf):
        return {"all": [_dump(c) for c in node.all]}
    if isinstance(node, AnyOf):
        return {"any": [_dump(c) for c in node.any]}
    if isinstance(node, NotOf):
        return {"not": _dump(node.not_)}
    out: dict[str, Any] = {"field": node.field, "op": node.op}
    if node.value is not None:
        out["value"] = node.value
    return out


def validate_condition(raw: object) -> dict[str, Any]:
    """Validasi + normalisasi (JSON-aman). Tak valid → `ConditionInvalid` (422)."""
    _walk(raw, 1, [0])
    try:
        node = TypeAdapter(Node).validate_python(raw)
    except ValidationError:
        raise ConditionInvalid("condition does not match the allowed schema") from None
    _validate_node(node)
    return _dump(node)


def condition_fields(cond: Mapping[str, Any]) -> set[str]:
    """Nama field yang dipakai kondisi (untuk snapshot konteks)."""
    if "field" in cond:
        return {str(cond["field"])}
    out: set[str] = set()
    for key in ("all", "any"):
        for child in cond.get(key, ()):
            out |= condition_fields(child)
    if "not" in cond:
        out |= condition_fields(cond["not"])
    return out


# ------------------------------------------------------------------------------- evaluator
def _is_empty(value: object) -> bool:
    return value is None or value == "" or (isinstance(value, list | tuple | set) and not value)


def _as_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, Decimal | int | str):
        return None
    try:
        out = Decimal(value) if not isinstance(value, Decimal) else value
    except InvalidOperation:
        return None
    return out if out.is_finite() else None


def _as_uuid(value: object) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            return None
    return None


def _norm(ftype: str, value: object) -> object:
    if ftype == "decimal":
        return _as_decimal(value)
    if ftype in ("uuid", "uuid_list"):
        return _as_uuid(value)
    return value


def _eval_predicate(p: Mapping[str, Any], ctx: Mapping[str, Any]) -> bool:
    try:
        ftype, _ = _field_spec(str(p["field"]))
        op = p["op"]
        actual = ctx.get(p["field"])
        if op == "is_empty":
            return _is_empty(actual)
        if _is_empty(actual):
            return False
        expected: Any = p.get("value")
        if ftype == "uuid_list":
            have = (
                {_as_uuid(v) for v in actual} if isinstance(actual, list | tuple | set) else set()
            )
            return bool(have & {_as_uuid(v) for v in expected})
        if ftype == "custom":
            return _eval_custom(op, actual, expected)
        left = _norm(ftype, actual)
        if left is None:
            return False
        if op in ("in", "not_in"):
            hit = left in {_norm(ftype, v) for v in expected}
            return hit if op == "in" else not hit
        if op == "between":
            low, high = (_norm(ftype, v) for v in expected)
            return bool(low <= left <= high)  # type: ignore[operator]
        right = _norm(ftype, expected)
        return _compare(op, left, right)
    except (TypeError, KeyError, ValueError, InvalidOperation):
        return False


def _compare(op: str, left: Any, right: Any) -> bool:
    if op == "eq":
        return bool(left == right)
    if op == "ne":
        return bool(left != right)
    if op == "gt":
        return bool(left > right)
    if op == "gte":
        return bool(left >= right)
    if op == "lt":
        return bool(left < right)
    if op == "lte":
        return bool(left <= right)
    return False


def _eval_custom(op: str, actual: Any, expected: Any) -> bool:
    if op in ("gt", "gte", "lt", "lte", "between"):
        left = _as_decimal(actual)
        if left is None:
            return False
        if op == "between":
            low, high = (_as_decimal(v) for v in expected)
            return low is not None and high is not None and low <= left <= high
        right = _as_decimal(expected)
        return right is not None and _compare(op, left, right)
    if op in ("in", "not_in"):
        hit = any(_loose_eq(actual, v) for v in expected)
        return hit if op == "in" else not hit
    if op == "eq":
        return _loose_eq(actual, expected)
    return not _loose_eq(actual, expected)  # ne


def _loose_eq(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    a, e = _as_decimal(actual), _as_decimal(expected)
    if (
        a is not None
        and e is not None
        and not (isinstance(actual, str) and isinstance(expected, str))
    ):
        return a == e
    return bool(actual == expected)


def evaluate(cond: Mapping[str, Any] | None, ctx: Mapping[str, Any]) -> bool:
    """`True` bila `cond` terpenuhi oleh `ctx`. `cond=None` (route default) → `True`."""
    if cond is None:
        return True
    try:
        if "all" in cond:
            return all(evaluate(c, ctx) for c in cond["all"])
        if "any" in cond:
            return any(evaluate(c, ctx) for c in cond["any"])
        if "not" in cond:
            return not evaluate(cond["not"], ctx)
        return _eval_predicate(cond, ctx)
    except (TypeError, KeyError, RecursionError):
        return False
