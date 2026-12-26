"""Unit evaluator & validator kondisi cabang approval (ADR 0018 §3)."""

from decimal import Decimal
from uuid import uuid4

import pytest

from app.modules.approval.conditions import evaluate, validate_condition
from app.modules.approval.errors import ConditionInvalid


def pred(field: str, op: str, value: object = None) -> dict[str, object]:
    out: dict[str, object] = {"field": field, "op": op}
    if value is not None:
        out["value"] = value
    return out


def ev(cond: dict[str, object], ctx: dict[str, object]) -> bool:
    return evaluate(validate_condition(cond), ctx)


def test_amount_operators_use_decimal_strings() -> None:
    ctx = {"amount": Decimal("50000000.0000")}
    assert ev(pred("amount", "gt", "49999999.9999"), ctx)
    assert not ev(pred("amount", "gt", "50000000"), ctx)
    assert ev(pred("amount", "gte", "50000000"), ctx)
    assert ev(pred("amount", "lte", "50000000"), ctx)
    assert not ev(pred("amount", "lt", "50000000"), ctx)
    assert ev(pred("amount", "eq", "50000000.00"), ctx)
    assert ev(pred("amount", "ne", "1"), ctx)
    assert ev(pred("amount", "between", ["1", "50000000"]), ctx)
    assert not ev(pred("amount", "between", ["50000001", "60000000"]), ctx)
    assert ev(pred("amount", "between", ["50000000", "50000000"]), ctx)  # batas sama boleh
    assert ev(pred("amount", "in", ["1", "50000000"]), ctx)
    assert ev(pred("amount", "not_in", ["1", "2"]), ctx)
    assert evaluate(validate_condition(pred("amount", "gt", "0.1")), {"amount": Decimal("0.3")})


def test_decimal_precision_has_no_float_drift() -> None:
    cond = pred("amount", "eq", "0.3")
    assert ev(cond, {"amount": Decimal("0.1") + Decimal("0.2")})


def test_float_values_are_rejected() -> None:
    with pytest.raises(ConditionInvalid):
        validate_condition(pred("amount", "gt", 1.5))


def test_uuid_and_list_fields() -> None:
    branch, other, cat = uuid4(), uuid4(), uuid4()
    assert ev(pred("branch_id", "in", [str(branch), str(other)]), {"branch_id": branch})
    assert ev(pred("branch_id", "eq", str(branch)), {"branch_id": str(branch)})
    assert not ev(pred("branch_id", "ne", str(branch)), {"branch_id": branch})
    assert ev(pred("category_ids", "contains_any", [str(cat)]), {"category_ids": [cat, other]})
    assert not ev(pred("category_ids", "contains_any", [str(cat)]), {"category_ids": [other]})
    assert ev(pred("category_ids", "is_empty"), {"category_ids": []})
    assert not ev(pred("department_id", "is_empty"), {"department_id": other})


def test_missing_or_null_field_is_false_except_is_empty() -> None:
    assert not ev(pred("amount", "gt", "1"), {})
    assert not ev(pred("amount", "ne", "1"), {"amount": None})
    assert not ev(pred("branch_id", "not_in", [str(uuid4())]), {"branch_id": None})
    assert ev(pred("branch_id", "is_empty"), {})
    assert ev({"not": pred("amount", "gt", "1")}, {})  # not(false) = true


def test_custom_fields_string_bool_and_numeric() -> None:
    assert ev(pred("custom.cost_center", "eq", "OPS"), {"custom.cost_center": "OPS"})
    assert not ev(pred("custom.cost_center", "eq", "OPS"), {"custom.cost_center": "HR"})
    assert ev(pred("custom.urgent", "eq", True), {"custom.urgent": True})
    assert not ev(pred("custom.urgent", "eq", True), {"custom.urgent": 1})
    assert ev(pred("custom.qty", "gt", "5"), {"custom.qty": "7"})
    assert not ev(pred("custom.qty", "gt", "5"), {"custom.qty": "abc"})
    assert ev(pred("custom.cost_center", "in", ["OPS", "HR"]), {"custom.cost_center": "HR"})


def test_nested_all_any_not() -> None:
    branch = uuid4()
    cond = {
        "all": [
            pred("amount", "gt", "50000000"),
            {"any": [pred("branch_id", "in", [str(branch)]), pred("custom.cc", "eq", "OPS")]},
            {"not": pred("department_id", "is_empty")},
        ]
    }
    base = {"amount": Decimal("60000000"), "department_id": uuid4()}
    assert ev(cond, {**base, "branch_id": branch})
    assert ev(cond, {**base, "custom.cc": "OPS"})
    assert not ev(cond, {**base, "custom.cc": "X"})
    assert not ev(cond, {"amount": Decimal("1"), "branch_id": branch})
    assert evaluate(None, {})  # route default


@pytest.mark.parametrize(
    "bad",
    [
        pred("unknown_field", "eq", "x"),
        pred("amount", "regex", "x"),
        pred("amount", "contains_any", ["1"]),
        pred("category_ids", "eq", str(uuid4())),
        pred("amount", "gt", "abc"),
        pred("amount", "gt", ["1"]),
        pred("amount", "between", ["1"]),
        pred("amount", "between", ["100", "1"]),  # batas terbalik (#190)
        pred("custom.size", "between", ["5", "4.99"]),
        pred("custom.note", "eq", "a\x00b"),  # NUL tak bisa disimpan di JSONB (#190)
        pred("custom.note", "in", ["ok", "a\x00"]),
        pred("branch_id", "eq", "bukan-uuid"),
        pred("amount", "is_empty", "1"),
        pred("amount", "in", []),
        pred("custom.", "eq", "x"),
        pred("custom.a-b; drop", "eq", "x"),
        {"field": "amount", "op": "gt", "value": "1", "extra": 1},
        {"all": []},
        {"all": [pred("amount", "gt", "1")], "any": []},
        {"xor": [pred("amount", "gt", "1")]},
        {"not": pred("amount", "gt", "1"), "all": [pred("amount", "gt", "1")]},
        "amount > 1",
        [],
    ],
)
def test_invalid_conditions_are_rejected(bad: object) -> None:
    with pytest.raises(ConditionInvalid):
        validate_condition(bad)


def test_depth_and_size_limits() -> None:
    node: dict[str, object] = pred("amount", "gt", "1")
    for _ in range(3):
        node = {"all": [node]}
    validate_condition(node)  # kedalaman 4 masih boleh
    with pytest.raises(ConditionInvalid):
        validate_condition({"all": [node]})  # kedalaman 5
    many = {"all": [pred("amount", "gt", str(i)) for i in range(20)]}
    validate_condition(many)
    too_many = {"all": [{"any": [pred("amount", "gt", "1")] * 20} for _ in range(3)]}
    with pytest.raises(ConditionInvalid):
        validate_condition(too_many)  # 60 predikat > 50
    deep: dict[str, object] = pred("amount", "gt", "1")
    for _ in range(5000):
        deep = {"not": deep}
    with pytest.raises(ConditionInvalid):
        validate_condition(deep)


def test_evaluator_never_raises_on_garbage_context() -> None:
    cond = validate_condition(pred("amount", "gt", "1"))
    assert not evaluate(cond, {"amount": object()})
    assert not evaluate(cond, {"amount": "not-a-number"})
    assert not evaluate({"field": "amount"}, {})  # node cacat -> false
