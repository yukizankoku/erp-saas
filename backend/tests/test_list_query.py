"""Grammar list standar (ADR 0019 §3/§6): parse, whitelist, dan penolakan — tanpa database."""

import dataclasses
import re
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from starlette.requests import Request

import app.main  # noqa: F401  (mengimpor semua model modul)
from app.framework.errors import InvalidListParam, ListFieldNotAllowed
from app.framework.list_query import (
    FilterTerm,
    ListParams,
    apply_list_query,
    like_pattern,
    list_params_dependency,
)
from app.framework.ui_meta import ui_models
from app.modules.org.models import Branch, Company, Warehouse


def _request(query: str) -> Request:
    return Request({"type": "http", "query_string": query.encode(), "headers": []})


def _params(query: str, *, q_min: int = 2) -> ListParams:
    dep = list_params_dependency(q_min_length=q_min)
    return dep(_request(query), q=None, page=1, page_size=50, sort=None, group_by=None)  # type: ignore[no-any-return]


def _sql(model: Any, params: ListParams, **kw: Any) -> str:
    ui, _ = ui_models()[model.__ui__.key]
    q = apply_list_query(sa.select(model), ui, params, model=model, **kw)
    return str(
        q.ordered.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )


def _f(field: str, op: str, raw: str) -> FilterTerm:
    return FilterTerm(field, op, raw, f"filter[{field}][{op}]")


def test_filter_params_parse_from_query_string() -> None:
    p = _params("filter[code][eq]=A&filter[company_id][in]=x,y&other=1")
    assert [(t.field, t.op, t.raw) for t in p.filters] == [
        ("code", "eq", "A"),
        ("company_id", "in", "x,y"),
    ]
    for bad in ("filter[code]=A", "filter[code][eq][x]=A", "filter[][eq]=A", "filter[a]=1"):
        with pytest.raises(InvalidListParam):
            _params(bad)


def test_sort_shape_and_q_bounds() -> None:
    dep = list_params_dependency()
    req = _request("")
    for bad in ("a,b,c,d", "a,,b", "A", "-", "a b"):
        with pytest.raises(InvalidListParam):
            dep(req, q=None, page=1, page_size=50, sort=bad, group_by=None)
    with pytest.raises(InvalidListParam):
        dep(req, q="x", page=1, page_size=50, sort=None, group_by=None)
    assert dep(req, q="xy", page=1, page_size=50, sort=None, group_by=None).q == "xy"
    legacy = list_params_dependency(q_min_length=1)
    assert legacy(req, q="x", page=1, page_size=50, sort=None, group_by=None).q == "x"


def test_default_sort_has_id_tiebreaker_and_user_sort_replaces_default() -> None:
    assert re.search(
        r"ORDER BY branches\.code ASC, branches\.id ASC$",
        _sql(Branch, ListParams(), default_sort=("code",)),
    )
    sql = _sql(Branch, ListParams(sort=("-code",)), default_sort=("name",))
    assert sql.endswith("ORDER BY branches.code DESC, branches.id ASC")
    assert _sql(Company, ListParams(), default_sort=("-id",)).endswith("ORDER BY companies.id DESC")


@pytest.mark.parametrize(
    ("params", "loc"),
    [
        (ListParams(sort=("npwp",)), "sort"),  # redaksi, tak di sortable
        (ListParams(sort=("nope",)), "sort"),  # tak dikenal
        (ListParams(sort=("id",)), "sort"),  # kolom sistem
        (ListParams(sort=("address",)), "sort"),  # terekspos tapi tak sortable
        (ListParams(group_by="legal_name"), "group_by"),  # tak groupable
        (ListParams(group_by="npwp"), "group_by"),
        (ListParams(filters=(_f("npwp", "eq", "1"),)), "filter[npwp][eq]"),
        (ListParams(filters=(_f("nope", "bogus", "1"),)), "filter[nope][bogus]"),
        (ListParams(filters=(_f("legal_name", "eq", "x"),)), "filter[legal_name][eq]"),
    ],
)
def test_non_whitelisted_fields_are_identical_422(params: ListParams, loc: str) -> None:
    with pytest.raises(ListFieldNotAllowed) as err:
        _sql(Company, params)
    assert err.value.loc == ("query", loc)
    assert (err.value.code, err.value.status_code) == ("list.field_not_allowed", 422)


def test_q_uses_escaped_ilike_over_searchable_columns() -> None:
    sql = _sql(Company, ListParams(q="a_%"))
    assert "companies.code ILIKE" in sql and "companies.legal_name ILIKE" in sql
    assert "ESCAPE '\\'" in sql and "a\\_\\%" in sql
    assert like_pattern("a\\b") == "%a\\\\b%"


def _sql_filterable(model: Any, *names: str, params: ListParams) -> str:
    """Seperti `_sql`, tapi `filterable` diperlebar agar op `contains`/`isnull` teruji."""
    ui = dataclasses.replace(ui_models()[model.__ui__.key][0], filterable=names)
    q = apply_list_query(sa.select(model), ui, params, model=model)
    return str(
        q.ordered.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )


def test_typed_ops_and_value_parsing() -> None:
    uid = "01a29850-8dbf-787e-844b-0ac8e2867722"
    sql = _sql_filterable(
        Branch,
        "company_id",
        "code",
        "name",
        params=ListParams(
            filters=(
                _f("company_id", "in", uid),
                _f("code", "contains", "a_b"),
                _f("name", "isnull", "false"),
                _f("code", "ne", "X"),
            )
        ),
    )
    assert "branches.company_id IN" in sql and "branches.name IS NOT NULL" in sql
    assert "ILIKE '%%a\\_b%%'" in sql and "branches.code IS DISTINCT FROM 'X'" in sql
    for field, op, raw in (
        ("company_id", "eq", "bukan-uuid"),
        ("company_id", "gt", uid),  # op tak berlaku untuk reference
        ("company_id", "contains", "a"),
        ("company_id", "in", ",".join([uid] * 51)),
        ("company_id", "in", ""),
        ("name", "isnull", "maybe"),
        ("name", "contains", ""),
        ("code", "eq", "a\x00b"),
        ("code", "between", "a"),
    ):
        with pytest.raises(InvalidListParam):
            _sql_filterable(
                Branch,
                "company_id",
                "code",
                "name",
                params=ListParams(filters=(_f(field, op, raw),)),
            )


def test_number_date_boolean_parsing_by_column_type() -> None:
    sql = _sql_filterable(
        Company,
        "fiscal_year_start_month",
        "created_at",
        params=ListParams(
            filters=(
                _f("fiscal_year_start_month", "between", "2,6"),
                _f("created_at", "gte", "2026-01-01T00:00:00+07:00"),
            )
        ),
    )
    assert "BETWEEN 2 AND 6" in sql and "companies.created_at >= '2026-01-01" in sql
    for field, op, raw in (
        ("fiscal_year_start_month", "eq", "1.5"),
        ("fiscal_year_start_month", "eq", "99999999999999999999"),
        ("created_at", "gte", "kemarin"),
        ("created_at", "between", "2026-01-01"),
    ):
        with pytest.raises(InvalidListParam):
            _sql_filterable(
                Company,
                "fiscal_year_start_month",
                "created_at",
                params=ListParams(filters=(_f(field, op, raw),)),
            )


def test_select_filter_rejects_unknown_option() -> None:
    with pytest.raises(InvalidListParam):
        _sql(Company, ListParams(filters=(_f("default_language", "eq", "fr"),)))
    assert "default_language = 'id'" in _sql(
        Company, ListParams(filters=(_f("default_language", "eq", "id"),))
    )


def test_group_by_orders_by_group_first_and_warehouse_flags() -> None:
    sql = _sql(Company, ListParams(group_by="functional_currency", sort=("code",)))
    assert sql.endswith(
        "ORDER BY companies.functional_currency ASC, companies.code ASC, companies.id ASC"
    )
    # reference otomatis groupable karena filterable
    assert "ORDER BY warehouses.branch_id ASC" in _sql(Warehouse, ListParams(group_by="branch_id"))
