"""Spesifikasi isolasi untuk sumber daya modul hasil `scripts/new_module.py` (ADR 0021).

Rutenya berbentuk sama, jadi spesifikasinya diturunkan dari registry: modul baru ikut diuji tanpa
menulis apa pun. Rute tambahan yang ditulis tangan tetap wajib punya entri di `specs.py`.
"""

from collections.abc import Awaitable, Callable
from typing import Any, get_args
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.framework.approval import spec_of
from app.framework.recycle import child_tables, record_models
from app.framework.resource_registry import Resource, references_of, resources
from app.framework.ui_meta import LinesUI, lines_of
from app.modules.generated import GENERATED_MODULES
from tests.isolation.harness import Call, IsolationSpec, RouteKey, SeedEnv

HEADERS = {"If-Match": '"1"'}


def _new_code() -> str:
    return uuid7().hex[-12:].upper()


async def _body(
    session: AsyncSession, resource: Resource, env: SeedEnv, code: str
) -> dict[str, Any]:
    """Isi minimal yang sah: contoh impor + rujukan wajib yang dibuat baru di tenant A."""
    fields = resource.ui.create_schema.model_fields
    body = {k: v for k, v in resource.examples.items() if k in fields} | {"code": code}
    for index in resource.model.__table__.indexes:  # type: ignore[attr-defined]
        if index.unique and (column := list(index.columns.keys())[-1]) in body:
            body[column] = code  # data uji dibuat berkali-kali: contohnya tidak boleh kembar
    if "company_id" in fields:
        body["company_id"] = str(env.world.company_x)
    for column, key in references_of(resource.model).items():
        # Kolom warisan (`__inherits__`) tidak ada di input.
        if column != "company_id" and column in fields and fields[column].is_required():
            body[column] = str(await _create(session, resources.require(key), env))
    if (lines := lines_of(resource.model)) is not None:
        body["lines"] = [await _line(session, lines, env)]
    if fit := FIT.get(resource.key):
        await fit(session, env, body)
    return body


async def _line(
    session: AsyncSession, lines: LinesUI, env: SeedEnv, *, all_refs: bool = False
) -> dict[str, Any]:
    """Satu baris sah (ADR 0024): isian wajib (`all_refs`: juga semua rujukan), rujukan dibuat baru
    di tenant `env`."""
    columns = record_models()[lines.table].__table__.columns  # type: ignore[attr-defined]
    line: dict[str, Any] = {}
    for name, info in lines.input_schema.model_fields.items():
        ref = lines.fields.get(name)
        if not (info.is_required() or (all_refs and ref is not None and ref.ref is not None)):
            continue
        if ref is not None and ref.ref is not None:
            line[name] = str(await _create(session, resources.require(ref.ref), env))
        elif isinstance(columns[name].type, sa.Date):
            line[name] = "2026-12-31"
        elif isinstance(columns[name].type, sa.Numeric | sa.Integer):
            line[name] = "1"
        else:
            options = get_args(info.annotation)
            line[name] = options[0] if options else "x"
    return line


async def _derived_unit(session: AsyncSession, env: SeedEnv, body: dict[str, Any]) -> None:
    """Satuan produk harus turunan satuan stok produknya (#421): satuan acak ditolak."""
    products = resources.require("products.product")
    product = await products.service(session).get(UUID(body["product_id"]))
    units = resources.require("products.unit")
    unit = await _body(session, units, env, _new_code())
    unit |= {"base_unit_id": str(product.unit_id), "factor": "12"}
    record = await units.service(session).create(units.ui.create_schema(**unit))
    body["unit_id"] = str(record.id)


# Isian yang harus saling cocok, tidak cukup rujukan acak.
FIT = {"products.product_unit": _derived_unit}


async def _create(session: AsyncSession, resource: Resource, env: SeedEnv) -> UUID:
    body = await _body(session, resource, env, _new_code())
    record = await resource.service(session).create(resource.ui.create_schema(**body))
    record_id: UUID = record.id
    return record_id


async def _seed(env: SeedEnv, make: Callable[[AsyncSession], Awaitable[Any]]) -> Any:
    async with env.factory() as session:
        with tenant_context(env.tenant_id, user_id=env.world.owner_id):
            out = await make(session)
            await session.commit()
            return out


async def _row(admin: AsyncEngine, table: str, record_id: UUID) -> Any:
    sql = f"SELECT version, code, deleted_at FROM {table} WHERE id = :i"  # noqa: S608
    async with admin.connect() as conn:
        return (await conn.execute(sa.text(sql), {"i": record_id})).one()


def _specs(resource: Resource) -> dict[RouteKey, IsolationSpec]:
    base = f"/api/v1{resource.ui.endpoints.base}"
    module, menu = resource.key.split(".")
    table: str = resource.model.__tablename__
    in_company = "company_id" in resource.ui.create_schema.model_fields
    made: list[UUID] = []
    codes: list[str] = []

    async def fresh(env: SeedEnv) -> UUID:
        made.append(await _seed(env, lambda s: _create(s, resource, env)))
        return made[-1]

    async def untouched(env: SeedEnv) -> bool:
        row = await _row(env.admin, table, made[-1])
        return row.version == 1 and row.deleted_at is None

    async def changed(env: SeedEnv) -> bool:
        return not await untouched(env)

    async def not_written(env: SeedEnv) -> bool:
        sql = f"SELECT count(*) FROM {table} WHERE tenant_id = :t AND code = :c"  # noqa: S608
        async with env.admin.connect() as conn:
            found = await conn.scalar(sa.text(sql), {"t": env.tenant_id, "c": codes[-1]})
        return found == 0

    def one(method: str, **call: Any) -> Callable[[SeedEnv], Awaitable[Call]]:
        async def seed(env: SeedEnv) -> Call:
            return Call(method, f"{base}/{await fresh(env)}", **call)

        return seed

    async def submitted(env: SeedEnv) -> Call:
        return Call("POST", f"{base}/{await fresh(env)}/submit", headers=HEADERS)

    async def listed(env: SeedEnv) -> Call:
        return Call("GET", base, ids=(str(await fresh(env)),))

    async def exported(env: SeedEnv) -> Call:
        code = (await _row(env.admin, table, await fresh(env))).code
        return Call("GET", f"{base}/export?format=csv", ids=(code,))

    async def template(env: SeedEnv) -> Call:
        return Call("GET", f"{base}/import/template")

    async def created(env: SeedEnv) -> Call:
        codes.append(_new_code())
        body = await _seed(env, lambda s: _body(s, resource, env, codes[-1]))
        return Call("POST", base, json=body)

    async def imported(env: SeedEnv) -> Call:
        """Berkas menyebut kode milik A: B tidak menemukannya."""
        code = (await _row(env.admin, table, await fresh(env))).code
        cells = {"code": code, resource.ui.title_field: "Diubah"}
        if in_company:
            sql = sa.text("SELECT code FROM companies WHERE id = :i")
            async with env.admin.connect() as conn:
                cells["company_id"] = await conn.scalar(sql, {"i": env.world.company_x})
        if inherits := getattr(resource.model, "__inherits__", None):
            target = resources.require(references_of(resource.model)[inherits[0]]).model
            sql = sa.text(
                f"SELECT p.code FROM {target.__tablename__} p JOIN {table} c "  # noqa: S608
                f"ON c.{inherits[0]} = p.id WHERE c.id = :i"
            )
            async with env.admin.connect() as conn:
                cells[inherits[0]] = await conn.scalar(sql, {"i": made[-1]})
        text = f"{','.join(cells)}\n{','.join(cells.values())}\n"
        ids = (str(made[-1]),)
        params = {"dry_run": "false"}
        return Call("POST", f"{base}/import", params=params, content=text.encode(), ids=ids)

    lines = lines_of(resource.model)
    line_refs = lines is not None and any(f.ref for f in lines.fields.values())

    async def foreign_lines(env_a: SeedEnv, env_b: SeedEnv) -> list[dict[str, Any]]:
        assert lines is not None
        return [await _seed(env_a, lambda s: _line(s, lines, env_a, all_refs=True))]

    async def posted_foreign(env_a: SeedEnv, env_b: SeedEnv) -> Call:
        body = await _seed(env_b, lambda s: _body(s, resource, env_b, _new_code()))
        return Call("POST", base, json=body | {"lines": await foreign_lines(env_a, env_b)})

    async def patched_foreign(env_a: SeedEnv, env_b: SeedEnv) -> Call:
        own = await _seed(env_b, lambda s: _create(s, resource, env_b))
        body = {"lines": await foreign_lines(env_a, env_b)}
        return Call("PATCH", f"{base}/{own}", json=body, headers=HEADERS)

    refers = in_company or any(
        resource.ui.create_schema.model_fields[c].is_required()
        for c in references_of(resource.model)
        if c in resource.ui.create_schema.model_fields
    )
    item = f"{base}/{{{menu}_id}}"
    perms = tuple(f"{module}.{menu}.{a}" for a in ("view", "create", "edit"))
    submit: dict[RouteKey, IsolationSpec] = {}
    if spec_of(resource.model) is not None:
        submit["POST", f"{item}/submit"] = IsolationSpec(
            seed=submitted, intact=untouched, effect=changed
        )
    imports: dict[RouteKey, IsolationSpec] = {}
    if lines is None:  # dokumen berbaris belum punya rute impor
        imports = {
            ("GET", f"{base}/import/template"): IsolationSpec(seed=template, cross_tenant="self"),
            ("POST", f"{base}/import"): IsolationSpec(
                seed=imported,
                cross_tenant="self",
                intact=untouched,
                effect=changed,
                extra_permissions=perms,
            ),
        }
    return (
        submit
        | imports
        | {
            ("GET", base): IsolationSpec(seed=listed, cross_tenant="empty"),
            ("POST", base): IsolationSpec(
                seed=created,
                intact=not_written,
                cross_tenant="reference_invalid" if refers else "own_tenant",
                own_table=None if refers else table,
                foreign=posted_foreign if line_refs else None,
            ),
            ("GET", item): IsolationSpec(seed=one("GET")),
            ("PATCH", item): IsolationSpec(
                seed=one("PATCH", json={resource.ui.title_field: "Diubah"}, headers=HEADERS),
                intact=untouched,
                effect=changed,
                foreign=patched_foreign if line_refs else None,
            ),
            ("DELETE", item): IsolationSpec(
                seed=one("DELETE", headers=HEADERS), intact=untouched, effect=changed
            ),
            ("GET", f"{base}/export"): IsolationSpec(
                seed=exported, cross_tenant="file", extra_permissions=perms[:1]
            ),
        }
    )


def generated_specs() -> dict[RouteKey, IsolationSpec]:
    out: dict[RouteKey, IsolationSpec] = {}
    for key in resources:
        if key.split(".")[0] in GENERATED_MODULES:
            out |= _specs(resources.require(key))
    return out


async def enable_generated_modules(admin: AsyncEngine, tenant_id: UUID, role: str) -> None:
    """Modul non-core mati secara bawaan; harness butuh keduanya aktif dan tabelnya bisa ditulis."""
    async with admin.begin() as conn:
        for name in GENERATED_MODULES:
            await conn.execute(
                sa.text(
                    "INSERT INTO tenant_modules (id, tenant_id, module_key, enabled) "
                    "VALUES (:i, :t, :m, true)"
                ),
                {"i": uuid7(), "t": tenant_id, "m": name},
            )
        for key in resources:
            if key.split(".")[0] in GENERATED_MODULES:
                model = resources.require(key).model
                for table in (model.__tablename__, *child_tables(model)):
                    await conn.execute(
                        sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {role}")
                    )
