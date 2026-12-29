"""Unit dynamic fields (ADR 0014): normalisasi per tipe, config, filter, guard repository, meta."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.core.db import Base
from app.framework.attachments.repository import AttachmentRepository
from app.framework.custom_fields import models as _models  # noqa: F401
from app.framework.custom_fields.errors import (
    ITEM_CODES,
    CustomFieldsInvalid,
    DefinitionInvalid,
    FieldIssue,
    NotFilterable,
)
from app.framework.custom_fields.field_types import (
    FieldSpec,
    ValueIssue,
    is_empty,
    normalize_value,
    validate_config,
    validate_default,
)
from app.framework.custom_fields.filters import custom_filter_criteria
from app.framework.custom_fields.registry import CustomizableRegistry, customizable
from app.framework.custom_fields.validated import ValidatedCustomFields
from app.framework.custom_fields.visibility import is_editable, is_visible
from app.framework.errors import _MESSAGES, ProblemError
from app.framework.record import BaseRecord
from app.modules.generated import GENERATED_MODULES
from app.modules.org import custom_fields as _org_cf  # noqa: F401
from app.modules.org.models import Branch, Company
from app.modules.org.repositories import CompanyRepository
from tests.integration.models import Item, ItemRepository


def spec(field_type: str, **config: Any) -> FieldSpec:
    base: dict[str, Any] = {}
    if field_type in ("choice", "multi_choice") and "options" not in config:
        base["options"] = [
            {"value": "a", "label": {"id": "A"}},
            {"value": "b_2", "label": {"id": "B"}},
        ]
    if field_type == "relation":
        base["target_model"] = "org.branch"
    return FieldSpec("k", field_type, validate_config(field_type, {**base, **config}))


def code_of(s: FieldSpec, raw: Any) -> str:
    with pytest.raises(ValueIssue) as exc:
        normalize_value(s, raw)
    return exc.value.code


def test_text_trims_and_checks_length() -> None:
    s = spec("text", min_length=2, max_length=5)
    assert normalize_value(s, "  abc ") == "abc"
    assert code_of(s, "a") == "min_length"
    assert code_of(s, "abcdef") == "max_length"
    assert code_of(s, 5) == "type"
    assert code_of(spec("text"), "x" * 256) == "max_length"  # default 255


def test_integer_rejects_bool_float_and_range() -> None:
    s = spec("integer", min=1, max=10)
    assert normalize_value(s, 5) == 5
    for bad in (True, 5.0, "5", None):
        assert code_of(s, bad) == "type"
    assert code_of(s, 0) == "min" and code_of(s, 11) == "max"
    assert code_of(spec("integer"), 2**63) == "type"


def test_decimal_canonical_string_fixed_scale() -> None:
    s = spec("decimal", scale=2, min="0.00", max="100.00")
    assert normalize_value(s, "12.5") == "12.50"
    assert normalize_value(s, 7) == "7.00"
    assert normalize_value(s, Decimal("1.500")) == "1.50"  # nol berlebih boleh
    assert normalize_value(s, "-0.00") == "0.00"
    assert code_of(s, "1.234") == "scale"
    assert code_of(s, 1.5) == "type"  # float ditolak
    assert code_of(s, "NaN") == "type" and code_of(s, "1e400") == "type"
    assert code_of(s, "-1.00") == "min" and code_of(s, "100.01") == "max"
    assert normalize_value(spec("decimal", scale=0), "3") == "3"


def test_money_shape_currency_and_scale() -> None:
    s = spec("money", currency="IDR")
    assert normalize_value(s, {"amount": "1500", "currency": "IDR"}) == {
        "amount": "1500.00",
        "currency": "IDR",
    }
    assert normalize_value(s, {"amount": 2})["currency"] == "IDR"  # tetap dari config
    assert code_of(s, {"amount": "1", "currency": "USD"}) == "currency"
    assert code_of(s, {"amount": "1", "extra": 1}) == "type"
    assert code_of(s, "1500") == "type"
    free = spec("money")
    assert code_of(free, {"amount": "1"}) == "currency"  # tanpa mata uang tetap → wajib
    assert code_of(free, {"amount": "1", "currency": "idr"}) == "currency"
    assert code_of(free, {"amount": "1.001", "currency": "IDR"}) == "scale"


def test_date_and_datetime_canonical() -> None:
    d = spec("date", min="2026-01-01", max="2026-12-31")
    assert normalize_value(d, "2026-06-15") == "2026-06-15"
    assert normalize_value(d, date(2026, 6, 15)) == "2026-06-15"
    assert code_of(d, "2026-6-15") == "type" and code_of(d, "2026-13-01") == "type"
    assert code_of(d, datetime(2026, 6, 15, tzinfo=UTC)) == "type"
    assert code_of(d, "2025-12-31") == "min" and code_of(d, "2027-01-01") == "max"
    dt = spec("datetime")
    assert normalize_value(dt, "2026-06-15T10:00:00.999+07:00") == "2026-06-15T03:00:00Z"
    assert normalize_value(dt, "2026-06-15T10:00:00Z") == "2026-06-15T10:00:00Z"
    assert code_of(dt, "2026-06-15T10:00:00") == "type"  # tanpa zona ditolak
    assert code_of(dt, "bukan tanggal") == "type"
    # Tahun < 1000 tetap empat digit, jadi perbandingan teks min/max benar.
    assert normalize_value(dt, "0999-06-01T00:00:00Z") == "0999-06-01T00:00:00Z"
    recent = spec("datetime", min="2020-01-01T00:00:00Z")
    assert code_of(recent, "0999-06-01T00:00:00Z") == "min"


def test_boolean_choice_multi_relation_file() -> None:
    assert normalize_value(spec("boolean"), False) is False
    assert code_of(spec("boolean"), 1) == "type"
    c = spec("choice")
    assert normalize_value(c, "a") == "a"
    assert code_of(c, "zzz") == "choice" and code_of(c, 1) == "type"
    m = spec("multi_choice")
    assert normalize_value(m, ["b_2", "a", "a"]) == ["a", "b_2"]
    assert code_of(m, ["a", "x"]) == "choice" and code_of(m, "a") == "type"
    assert code_of(m, ["a"] * 51) == "type"
    uid = uuid4()
    r = spec("relation")
    assert normalize_value(r, str(uid).upper()) == str(uid)
    assert normalize_value(spec("file"), uid) == str(uid)
    assert code_of(r, "bukan-uuid") == "type" and code_of(r, 5) == "type"


def test_filter_normalization_skips_bounds_but_keeps_shape() -> None:
    s = spec("text", max_length=3)
    assert normalize_value(s, " panjang sekali ", for_filter=True) == "panjang sekali"
    assert normalize_value(spec("choice"), "lama", for_filter=True) == "lama"  # opsi sudah dihapus
    assert code_of(spec("decimal", scale=2), "1.234") == "scale"


def test_config_validation_rejects_unknown_and_bad_values() -> None:
    bad: list[tuple[str, dict[str, Any]]] = [
        ("text", {"regex": ".*"}),  # regex bebas dilarang (ReDoS)
        ("text", {"max_length": 4001}),
        ("text", {"min_length": 5, "max_length": 2}),
        ("integer", {"min": 5, "max": 1}),
        ("integer", {"min": True}),
        ("decimal", {"scale": 7}),
        ("money", {"currency": "rp"}),
        ("date", {"min": "2026-13-01"}),
        ("choice", {}),
        ("choice", {"options": [{"value": "A", "label": {"id": "x"}}]}),
        ("choice", {"options": [{"value": "a", "label": {"id": "x"}}] * 2}),
        ("choice", {"options": [{"value": "a", "label": {"en": "x"}}]}),  # label id wajib
        ("relation", {}),
        ("boolean", {"x": 1}),
    ]
    for field_type, config in bad:
        with pytest.raises(DefinitionInvalid):
            validate_config(field_type, config)
    with pytest.raises(DefinitionInvalid):
        validate_config("nope", {})
    with pytest.raises(DefinitionInvalid):
        validate_config(
            "choice", {"options": [{"value": f"v{i}", "label": {"id": "x"}} for i in range(201)]}
        )
    assert validate_config("decimal", {"min": 1})["min"] == "1.00"


def test_defaults_must_satisfy_rules() -> None:
    ok = FieldSpec("k", "integer", validate_config("integer", {"max": 5}), default_value=3)
    assert validate_default(ok) == 3
    with pytest.raises(DefinitionInvalid):
        validate_default(FieldSpec("k", "integer", {"max": 5}, default_value=9))
    with pytest.raises(DefinitionInvalid):
        validate_default(FieldSpec("k", "file", {}, default_value=str(uuid4())))


def test_is_empty_semantics() -> None:
    assert is_empty(None) and is_empty("") and is_empty([])
    assert not is_empty(False) and not is_empty(0) and not is_empty("0")


def test_visibility_rules() -> None:
    r1, r2 = uuid4(), uuid4()

    class Aud:
        def __init__(self, roles: set[UUID], grants_all: bool = False) -> None:
            self.role_ids = frozenset(roles)
            self.grants_all = grants_all

    open_field = FieldSpec("k", "boolean", {})
    narrow = FieldSpec(
        "k", "boolean", {}, visible_role_ids=frozenset({r1}), editable_role_ids=frozenset({r2})
    )
    assert is_visible(open_field, Aud(set())) and is_editable(open_field, Aud(set()))
    assert is_visible(narrow, Aud({r1})) and not is_editable(narrow, Aud({r1}))
    assert not is_visible(narrow, Aud({r2})) and not is_editable(narrow, Aud({r2}))  # tak terlihat
    assert is_visible(narrow, Aud(set(), grants_all=True))
    assert is_editable(narrow, Aud(set(), grants_all=True))
    assert not is_visible(FieldSpec("k", "boolean", {}, visible_role_ids=frozenset()), Aud({r1}))


def _sql(clause: Any) -> str:
    return str(
        clause.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": False})
    )


class _Aud:
    role_ids: frozenset[UUID] = frozenset()
    grants_all = False


def test_filter_builds_containment_queries() -> None:
    specs = {
        "color": FieldSpec("color", "text", {}, filterable=True),
        "tags": FieldSpec(
            "tags",
            "multi_choice",
            validate_config("multi_choice", {"options": [{"value": "a", "label": {"id": "A"}}]}),
            filterable=True,
        ),
        "hidden": FieldSpec(
            "hidden", "text", {}, filterable=True, visible_role_ids=frozenset({uuid4()})
        ),
        "plain": FieldSpec("plain", "text", {}),
    }
    eq = custom_filter_criteria(Company, specs, _Aud(), [("color", "eq", " red ")])
    assert "custom_fields @>" in _sql(eq)
    params = eq.compile(dialect=postgresql.dialect()).params
    assert list(params.values()) == [{"color": "red"}]
    many = custom_filter_criteria(Company, specs, _Aud(), [("color", "in", ["a", "b"])])
    assert _sql(many).count("@>") == 2 and " OR " in _sql(many)
    contains = custom_filter_criteria(Company, specs, _Aud(), [("tags", "contains", "a")])
    assert list(contains.compile(dialect=postgresql.dialect()).params.values()) == [{"tags": ["a"]}]
    for key, op in (
        ("plain", "eq"),  # tidak filterable
        ("hidden", "eq"),  # tak terlihat
        ("ghost", "eq"),  # tak dikenal
        ("color", "gt"),  # operator ditunda
        ("color", "contains"),
        ("tags", "eq"),
    ):
        with pytest.raises(NotFilterable):
            custom_filter_criteria(Company, specs, _Aud(), [(key, op, "x")])
    with pytest.raises(CustomFieldsInvalid) as exc:
        custom_filter_criteria(Company, specs, _Aud(), [("color", "eq", 5)])
    assert exc.value.errors == ({"loc": ["custom_fields", "color"], "code": "type"},)


def test_validated_custom_fields_is_immutable_dict() -> None:
    v = ValidatedCustomFields.trusted({"a": 1})
    assert v == {"a": 1} and dict(v) == {"a": 1}
    for mutate in (
        lambda: v.__setitem__("b", 2),
        lambda: v.update(b=2),
        lambda: v.pop("a"),
        lambda: v.clear(),
        lambda: v.setdefault("c", 1),
    ):
        with pytest.raises(TypeError):
            mutate()


def test_repository_accepts_only_validated_custom_fields() -> None:
    repo = CompanyRepository(None)  # type: ignore[arg-type]
    repo._check_values({"custom_fields": ValidatedCustomFields.trusted({"a": 1})}, allow_id=False)
    for raw in (
        {"a": 1},
        {},
    ):  # dict mentah ditolak walau kosong (bisa menghapus nilai tersembunyi)
        with pytest.raises(ValueError, match="prepare_write"):
            repo._check_values({"custom_fields": raw}, allow_id=False)


def test_non_customizable_models_accept_only_empty_custom_fields() -> None:
    repo = AttachmentRepository(None)  # type: ignore[arg-type]
    repo._check_values({"custom_fields": {}}, allow_id=False)
    with pytest.raises(ValueError, match="does not accept"):
        repo._check_values({"custom_fields": {"a": 1}}, allow_id=False)
    with pytest.raises(ValueError, match="does not accept"):
        repo._check_values(
            {"custom_fields": ValidatedCustomFields.trusted({"a": 1})}, allow_id=False
        )


def test_registry_rules() -> None:
    reg = CustomizableRegistry()
    reg.register("org.company", Company, CompanyRepository)
    with pytest.raises(ValueError):
        reg.register("org.company", Company, CompanyRepository)  # duplikat
    with pytest.raises(ValueError):
        reg.register("org.branch", Company, CompanyRepository)  # atribut model tak cocok
    with pytest.raises(ValueError):
        reg.register("Bad Key", Company, CompanyRepository)
    with pytest.raises(ValueError):
        reg.register("test.item", Item, CompanyRepository)  # repository bukan milik model
    assert reg.get("org.branch") is None and not reg.is_registered("org.branch")
    assert customizable.require("org.branch").has_company
    assert not customizable.require("org.company").has_company
    from app.framework.custom_fields.errors import ModelInvalid

    with pytest.raises(ModelInvalid):
        reg.require("org.branch")  # deny-by-default
    assert ItemRepository.model is Item


def _app_record_models() -> list[type[Any]]:
    out: list[type[Any]] = []
    stack = list(BaseRecord.__subclasses__())
    while stack:
        cls = stack.pop()
        stack.extend(cls.__subclasses__())
        if cls.__module__.startswith("app.") and hasattr(cls, "__tablename__"):
            out.append(cls)
    return out


def test_registry_and_gin_indexes_are_consistent() -> None:
    """Meta: setiap model customizable terdaftar + punya GIN jsonb_path_ops; model lain tidak."""
    declared = {
        m.__custom_fields_model__: m
        for m in _app_record_models()
        if getattr(m, "__custom_fields_model__", None) is not None
    }
    registered = {
        e.key: e.model for e in customizable.entries() if e.model.__module__.startswith("app.")
    }
    assert declared == registered
    by_hand = {key for key in declared if key.split(".")[0] not in GENERATED_MODULES}
    assert by_hand == {"org.company", "org.branch", "org.warehouse"}
    for key, model in declared.items():
        table = model.__table__
        gin = [
            ix
            for ix in table.indexes
            if ix.name == f"ix_{table.name}_custom_fields"
            and ix.dialect_options["postgresql"]["using"] == "gin"
            and ix.dialect_options["postgresql"]["ops"] == {"custom_fields": "jsonb_path_ops"}
        ]
        assert len(gin) == 1, key
    for model in _app_record_models():
        if getattr(model, "__custom_fields_model__", None) is None:
            assert not any(ix.name.endswith("_custom_fields") for ix in model.__table__.indexes)
    assert "custom_field_definitions" in Base.metadata.tables


def test_every_item_code_and_error_code_has_both_languages() -> None:
    for code in ITEM_CODES:
        for lang in ("id", "en"):
            title, detail = _MESSAGES[f"custom_field.item.{code}"][lang]
            assert title and detail
    for code in (
        "custom_field.invalid",
        "custom_field.model_invalid",
        "custom_field.definition_invalid",
        "custom_field.type_mismatch",
        "custom_field.key_reserved",
        "custom_field.limit_exceeded",
        "custom_field.not_filterable",
    ):
        assert set(_MESSAGES[code]) == {"id", "en"}


def test_invalid_error_carries_per_field_items_without_values() -> None:
    exc = CustomFieldsInvalid([FieldIssue("sku", "max_length"), FieldIssue(None, "too_large")])
    assert isinstance(exc, ProblemError) and exc.status_code == 422
    assert exc.errors == (
        {"loc": ["custom_fields", "sku"], "code": "max_length"},
        {"loc": ["custom_fields"], "code": "too_large"},
    )
    with pytest.raises(ValueError):
        FieldIssue("sku", "bogus")
    assert Branch.__custom_fields_model__ == "org.branch"
