"""Grammar list standar untuk endpoint list modul (ADR 0019 §3 & §6).

Dependency `list_params` (parse murni, tanpa metadata) + `apply_list_query(select, model_ui, params,
...)` yang memasang pencarian `q`, filter, group, dan urutan di atas `TenantRepository.select()`
(scope, tenant, dan soft delete tetap dari repository). Whitelist field berasal dari metadata
`__ui__` (`ui_meta`: `exposed_fields` + flag `searchable/sortable/filterable/groupable` +
`read_perm` terhadap izin pemanggil) — field tak dikenal/tak terekspos/tak berhak/tak ber-flag
semuanya ditolak dengan satu error `list.field_not_allowed` (hanya `loc` berbeda; tanpa oracle).

Paging deterministik: `id` selalu menjadi tie-breaker. `total` dihitung dari subkueri ber-`LIMIT
100001` (`total_exact=False` bila lebih dari 100000). Tanpa SQL dari input: nama kolom hanya lewat
whitelist, nilai selalu terparameter dan di-parse sesuai tipe kolom.
"""

import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any
from uuid import UUID

import sqlalchemy as sa
from fastapi import Query, Request
from pydantic import BaseModel, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy.session import ensure_tenant_bound
from app.framework.errors import InvalidListParam, ListFieldNotAllowed
from app.framework.ui_meta import (
    ModelUI,
    _check_options,
    _column,
    derive_type,
    exposed_fields,
    filter_ops,
    is_groupable,
    is_redacted,
    ui_models,
)

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MAX_PAGE = 10_000
MAX_Q_LENGTH = 100
MAX_SORT_KEYS = 3
MAX_IN_VALUES = 50
MAX_GROUPS = 200
COUNT_CAP = 100_000  # subkueri `LIMIT COUNT_CAP + 1`
_MAX_VALUE_LENGTH = 200
_INT64 = 2**63
CUSTOM_PREFIX = "cf."  # sama dengan kunci field kustom di metadata
_MAX_CUSTOM_LENGTH = 2000  # `in` memuat s.d. 50 nilai (UUID 36 karakter)

_FILTER_KEY = re.compile(r"^filter\[([^\[\]]{1,64})\]\[([^\[\]]{1,16})\]$")
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


# ------------------------------------------------------------------ parameter (parse murni)


@dataclass(frozen=True, slots=True)
class FilterTerm:
    field: str
    op: str
    raw: str  # nilai mentah; di-parse sesuai tipe kolom di `apply_list_query`
    param: str  # nama param asli (`filter[f][op]`) untuk `loc` error


@dataclass(frozen=True, slots=True)
class ListParams:
    page: int = 1
    page_size: int = DEFAULT_PAGE_SIZE
    q: str | None = None
    sort: tuple[str, ...] = ()  # kunci mentah, boleh berawalan `-`
    filters: tuple[FilterTerm, ...] = ()
    group_by: str | None = None


DEFAULT_LIST_PARAMS = ListParams()


class ListGroup(BaseModel):
    key: str | None  # `None` = kelompok NULL
    label: str
    count: int


@dataclass(frozen=True, slots=True)
class ListResult[T]:
    items: list[T]
    page: int
    page_size: int
    total: int
    total_exact: bool
    has_more: bool
    groups: list[ListGroup] | None = None
    groups_truncated: bool = False


_Q = Annotated[
    str | None,
    StringConstraints(strip_whitespace=True, max_length=MAX_Q_LENGTH),
    Query(description=f"Cari (ILIKE) pada kolom searchable; 2..{MAX_Q_LENGTH} karakter."),
]


def list_params_dependency(*, q_min_length: int = 2) -> Callable[..., ListParams]:
    """Pabrik dependency `ListParams`; `q_min_length` < 2 hanya demi endpoint lama."""

    def list_params(
        request: Request,
        q: _Q = None,
        page: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 1,
        page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
        sort: Annotated[
            str | None,
            Query(max_length=300, description="Mis. `-created_at,code` (maks. 3 kunci)."),
        ] = None,
        group_by: Annotated[str | None, Query(max_length=64)] = None,
    ) -> ListParams:
        needle = q or None
        if needle is not None and (len(needle) < q_min_length or "\x00" in needle):
            raise InvalidListParam("q")
        keys: tuple[str, ...] = ()
        if sort is not None and sort.strip():
            keys = tuple(k.strip() for k in sort.split(","))
            if len(keys) > MAX_SORT_KEYS or any(
                _NAME.fullmatch(k.removeprefix("-")) is None for k in keys
            ):
                raise InvalidListParam("sort")
        return ListParams(
            page=page,
            page_size=page_size,
            q=needle,
            sort=keys,
            filters=_parse_filters(request),
            group_by=(group_by.strip() or None) if group_by is not None else None,
        )

    return list_params


list_params = list_params_dependency()


def _parse_filters(request: Request) -> tuple[FilterTerm, ...]:
    terms: list[FilterTerm] = []
    for key, value in request.query_params.multi_items():
        if not key.startswith("filter["):
            continue
        match = _FILTER_KEY.fullmatch(key)
        if match is None:
            raise InvalidListParam("filter")
        terms.append(FilterTerm(match.group(1), match.group(2), value, key))
    if len(terms) > 20:
        raise InvalidListParam("filter")
    return tuple(terms)


def split_custom_filters(
    params: ListParams,
) -> tuple[ListParams, list[tuple[str, str, str]]]:
    """Pisahkan `filter[cf.<key>][op]` (ADR 0014 §6) dari filter kolom: `(params lain, [(key, op,
    nilai mentah)])`. Endpoint yang tidak memanggil ini tetap menolaknya (`list.field_not_allowed`).
    """
    custom: list[tuple[str, str, str]] = []
    rest: list[FilterTerm] = []
    for term in params.filters:
        if not term.field.startswith(CUSTOM_PREFIX):
            rest.append(term)
            continue
        if not term.raw or len(term.raw) > _MAX_CUSTOM_LENGTH or "\x00" in term.raw:
            raise InvalidListParam(term.param)
        custom.append((term.field.removeprefix(CUSTOM_PREFIX), term.op, term.raw))
    return (replace(params, filters=tuple(rest)) if custom else params), custom


# ------------------------------------------------------------------ whitelist & parse nilai


def like_pattern(q: str) -> str:
    """Pola `%q%` dengan `\\`, `%`, `_` di-escape agar dicocokkan literal (ESCAPE `\\`)."""
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@dataclass(frozen=True, slots=True)
class _Allowed:
    """Field yang boleh dipakai pemanggil: terekspos + boleh dibaca (`read_perm`) + ber-flag."""

    types: dict[str, str]  # field terbaca → tipe UI
    searchable: tuple[str, ...]
    sortable: frozenset[str]
    filterable: frozenset[str]
    groupable: frozenset[str]


def _allowed(ui: ModelUI, model: type, permissions: Collection[str]) -> _Allowed:
    types: dict[str, str] = {}
    for name in exposed_fields(ui, model):
        fui = ui.fields.get(name)
        if fui is not None and fui.read_perm and fui.read_perm not in permissions:
            continue
        typ = derive_type(model, name, fui)
        if typ is not None:
            types[name] = typ

    def flagged(names: Collection[str]) -> frozenset[str]:
        return frozenset(n for n in names if n in types and not is_redacted(model, n))

    return _Allowed(
        types=types,
        searchable=tuple(n for n in ui.searchable if n in flagged(ui.searchable)),
        sortable=flagged(ui.sortable),
        filterable=flagged(ui.filterable),
        groupable=flagged([n for n in types if is_groupable(ui, n, types[n])]),
    )


def _bad(param: str) -> InvalidListParam:
    return InvalidListParam(param)


def _scalar(model: type, name: str, typ: str, raw: str, param: str) -> Any:
    """Parse `raw` sesuai tipe kolom; gagal → 422 `request.invalid` (`loc` = param)."""
    if not raw or len(raw) > _MAX_VALUE_LENGTH or "\x00" in raw:
        raise _bad(param)
    col = _column(model, name)
    ctype = col.type if col is not None else None
    try:
        if isinstance(ctype, sa.Boolean):
            if raw not in ("true", "false"):
                raise ValueError(raw)
            return raw == "true"
        if isinstance(ctype, sa.Uuid):
            return UUID(raw)
        if isinstance(ctype, sa.DateTime):
            parsed = datetime.fromisoformat(raw)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        if isinstance(ctype, sa.Date):
            return date.fromisoformat(raw)
        if isinstance(ctype, sa.Integer):
            number = int(raw)
            if not -_INT64 <= number < _INT64:
                raise ValueError(raw)
            return number
        if isinstance(ctype, sa.Numeric):
            dec = Decimal(raw)
            if not dec.is_finite():
                raise ValueError(raw)
            return dec
    except (ValueError, InvalidOperation, OverflowError) as exc:
        raise _bad(param) from exc
    if col is not None and typ == "select":
        options = _check_options(model, col)
        if options is not None and raw not in options:
            raise _bad(param)
    return raw


def _filter_clause(model: type, name: str, typ: str, term: FilterTerm) -> Any:
    column = getattr(model, name)
    op, param = term.op, term.param
    if op not in filter_ops(typ):
        raise _bad(param)

    def one(raw: str) -> Any:
        return _scalar(model, name, typ, raw, param)

    if op == "eq":
        return column == one(term.raw)
    if op == "ne":
        return column.is_distinct_from(one(term.raw))
    if op == "in":
        parts = term.raw.split(",")
        if not 1 <= len(parts) <= MAX_IN_VALUES:
            raise _bad(param)
        return column.in_([one(p) for p in parts])
    if op in ("gt", "gte", "lt", "lte"):
        value = one(term.raw)
        return {
            "gt": column > value,
            "gte": column >= value,
            "lt": column < value,
            "lte": column <= value,
        }[op]
    if op == "between":
        parts = term.raw.split(",")
        if len(parts) != 2:
            raise _bad(param)
        return column.between(one(parts[0]), one(parts[1]))
    if op == "contains":
        col = _column(model, name)
        if col is None or not isinstance(col.type, sa.String) or len(term.raw) > MAX_Q_LENGTH:
            raise _bad(param)
        if not term.raw or "\x00" in term.raw:
            raise _bad(param)
        return column.ilike(like_pattern(term.raw), escape="\\")
    if op == "isnull":
        if term.raw not in ("true", "false"):
            raise _bad(param)
        return column.is_(None) if term.raw == "true" else column.is_not(None)
    raise _bad(param)  # op tak dikenal untuk field yang boleh dipakai


# ------------------------------------------------------------------ apply & eksekusi


@dataclass(frozen=True, slots=True)
class ListQuery[T]:
    """Hasil `apply_list_query`: `filtered` (tanpa urutan) utk count/group, `ordered` utk page."""

    filtered: sa.Select[T]
    ordered: sa.Select[T]
    params: ListParams
    group_column: Any | None  # kolom model untuk `group_by`

    async def execute(self, session: AsyncSession) -> ListResult[T]:
        await ensure_tenant_bound(session)
        p = self.params
        stmt = self.ordered.offset((p.page - 1) * p.page_size).limit(p.page_size + 1)
        rows: list[T] = list((await session.scalars(stmt)).all())
        count_stmt = sa.select(sa.func.count()).select_from(
            self.filtered.order_by(None)
            .with_only_columns(sa.literal_column("1"), maintain_column_froms=True)
            .limit(COUNT_CAP + 1)
            .subquery()
        )
        counted = int((await session.execute(count_stmt)).scalar_one())
        groups: list[ListGroup] | None = None
        truncated = False
        if self.group_column is not None:
            col = self.group_column
            grouped = (
                self.filtered.order_by(None)
                .with_only_columns(col.label("key"), sa.func.count().label("n"))
                .group_by(col)
                .order_by(col)
                .limit(MAX_GROUPS + 1)
            )
            found = (await session.execute(grouped)).all()
            truncated = len(found) > MAX_GROUPS
            groups = [
                ListGroup(
                    key=None if k is None else _key_text(k),
                    label="" if k is None else _key_text(k),
                    count=int(n),
                )
                for k, n in found[:MAX_GROUPS]
            ]
        return ListResult(
            items=rows[: p.page_size],
            page=p.page,
            page_size=p.page_size,
            total=min(counted, COUNT_CAP),
            total_exact=counted <= COUNT_CAP,
            has_more=len(rows) > p.page_size,
            groups=groups,
            groups_truncated=truncated,
        )


def _key_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def apply_list_query[T](
    select: sa.Select[T],
    model_ui: ModelUI,
    params: ListParams,
    *,
    permissions: Collection[str] = frozenset(),
    default_sort: Sequence[str] = ("id",),
    model: type | None = None,
) -> ListQuery[T]:
    """Pasang `q`/filter/group/sort di atas `select` (mis. `TenantRepository.select()`).

    `permissions` = izin pemanggil (`AccessContext.permissions`) untuk `read_perm` per field; tanpa
    itu field ber-`read_perm` tertutup (fail-closed). `default_sort` (dipercaya, tak diperiksa
    whitelist; boleh `-id`) dipakai bila `params.sort` kosong. `id` selalu jadi tie-breaker.
    """
    ui_model: Any = model if model is not None else ui_models()[model_ui.key][1]
    allowed = _allowed(model_ui, ui_model, permissions)

    group_col: Any | None = None
    if params.group_by is not None:
        if params.group_by not in allowed.groupable:
            raise ListFieldNotAllowed("group_by")
        group_col = getattr(ui_model, params.group_by)

    sort_keys = params.sort or tuple(default_sort)
    trusted = not params.sort
    order: list[Any] = []
    seen: set[str] = set()
    for key in sort_keys:
        name = key.removeprefix("-")
        if not trusted and name not in allowed.sortable:
            raise ListFieldNotAllowed("sort")
        if name in seen:
            raise InvalidListParam("sort")
        seen.add(name)
        column = getattr(ui_model, name)
        order.append(column.desc() if key.startswith("-") else column.asc())
    if "id" not in seen:
        order.append(ui_model.id.asc())

    clauses: list[Any] = []
    for term in params.filters:
        if term.field not in allowed.filterable:
            raise ListFieldNotAllowed(term.param)
        clauses.append(_filter_clause(ui_model, term.field, allowed.types[term.field], term))
    if params.q:
        if not allowed.searchable:
            raise ListFieldNotAllowed("q")
        pattern = like_pattern(params.q)
        clauses.append(
            sa.or_(*(getattr(ui_model, c).ilike(pattern, escape="\\") for c in allowed.searchable))
        )

    filtered = select.where(*clauses)
    if group_col is not None:
        order.insert(0, group_col.asc())
    return ListQuery(filtered, filtered.order_by(*order), params, group_col)
