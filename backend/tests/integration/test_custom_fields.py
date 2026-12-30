"""Dynamic fields pada PostgreSQL + RLS (CORE-DYN-01..05, ADR 0014)."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import NullPool
from sqlalchemy.sql.expression import ClauseElement, Executable

from app.core.ids import uuid7
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.attachments.models import STATUS_READY, Attachment
from app.framework.custom_fields.errors import (
    CustomFieldsInvalid,
    DefinitionInvalid,
    KeyReserved,
    LimitExceeded,
    ModelInvalid,
    NotFilterable,
    TypeMismatch,
)
from app.framework.custom_fields.service import (
    FIELDS_CONFIGURE,
    MAX_DEFINITIONS_PER_MODEL,
    CustomFieldService,
    DefinitionCreate,
    DefinitionUpdate,
)
from app.framework.errors import (
    CodeConflict,
    CompanyAccessDenied,
    PermissionDenied,
    RecordNotFound,
    RecordReferenceInvalid,
    ScopeDenied,
    register_record_error_handlers,
)
from app.framework.repository import TenantRepository
from app.modules.org.models import Branch, Company
from app.modules.org.schemas import BranchCreate, BranchUpdate, CompanyCreate, CompanyUpdate
from app.modules.org.services import BranchService, CompanyService, create_tenant
from tests.integration.conftest import APP_TEST_ROLE, unlimited_plan
from tests.integration.test_rls_meta import _alembic_config

Factory = async_sessionmaker[AsyncSession]
CONFIGURE = {FIELDS_CONFIGURE}
OWNER_SCOPE = DataScope.from_rows([], scope_all=True)


class Explain(Executable, ClauseElement):
    """`EXPLAIN <stmt>` dengan parameter terikat asli (bukan literal)."""

    inherit_cache = False

    def __init__(self, stmt: Any) -> None:
        self.stmt = stmt


@compiles(Explain, "postgresql")
def _compile_explain(element: Explain, compiler: Any, **kw: Any) -> str:
    return "EXPLAIN " + compiler.process(element.stmt, **kw)


@dataclass(frozen=True)
class Aud:
    role_ids: frozenset[UUID] = field(default_factory=frozenset)
    grants_all: bool = False


ADMIN = Aud(grants_all=True)
PLAIN = Aud()


@pytest.fixture(scope="session")
def cf_tables(database_url: str, rls_tables: None) -> Iterator[None]:
    def upgrade(connection: Connection) -> None:
        command.upgrade(_alembic_config(connection), "head")

    async def setup() -> None:
        engine = create_async_engine(database_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(upgrade)
                await conn.execute(text(f"GRANT SELECT ON tenants TO {APP_TEST_ROLE}"))
                await conn.execute(
                    text(
                        "GRANT SELECT, INSERT, UPDATE ON companies, branches, warehouses, "
                        f"custom_field_definitions, attachments TO {APP_TEST_ROLE}"
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(setup())
    yield


@pytest.fixture
def factory(session_factory: Factory, cf_tables: None) -> Factory:
    return session_factory


@asynccontextmanager
async def scope(
    factory: Factory,
    tenant: UUID,
    *,
    data_scope: DataScope | None = OWNER_SCOPE,
    commit: bool = True,
) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        with tenant_context(tenant, user_id=uuid7(), scope=data_scope):
            yield session
            if commit:
                await session.commit()
            else:
                await session.rollback()


async def new_tenant(admin: AsyncEngine) -> UUID:
    async with AsyncSession(admin) as session:
        tenant = await create_tenant(session, name="T", slug=f"t-{uuid7().hex}")
        tenant_id = tenant.id
        await unlimited_plan(session, tenant_id)
        await session.commit()
        return tenant_id


async def new_company(factory: Factory, tenant: UUID, code: str = "HQ") -> UUID:
    async with scope(factory, tenant) as s:
        return (await CompanyService(s).create(CompanyCreate(code=code, legal_name="PT X"))).id


async def new_branch(factory: Factory, tenant: UUID, company: UUID, code: str = "B1") -> UUID:
    async with scope(factory, tenant) as s:
        data = BranchCreate(company_id=company, code=code, name="Cabang")
        return (await BranchService(s).create(data)).id


async def define(
    factory: Factory,
    tenant: UUID,
    key: str,
    field_type: str = "text",
    *,
    model_key: str = "org.company",
    company_id: UUID | None = None,
    **kw: Any,
) -> UUID:
    kw.setdefault("label", {"id": key.upper(), "en": key})
    async with scope(factory, tenant) as s:
        row = await CustomFieldService(s).create_definition(
            DefinitionCreate(
                model_key=model_key,
                field_key=key,
                field_type=field_type,
                company_id=company_id,
                **kw,
            ),
            permissions=CONFIGURE,
            audience=ADMIN,
        )
        return row.id


async def write_company(
    factory: Factory,
    tenant: UUID,
    company: UUID,
    values: dict[str, Any],
    aud: Aud = ADMIN,
) -> dict[str, Any]:
    async with scope(factory, tenant) as s:
        current = await CompanyService(s).get(company)
        updated = await CompanyService(s).update(
            company,
            CompanyUpdate(custom_fields=values),
            expected_version=current.version,
            access=aud,
        )
        return dict(updated.custom_fields)


async def stored(factory: Factory, tenant: UUID, company: UUID) -> dict[str, Any]:
    async with scope(factory, tenant, commit=False) as s:
        return dict((await CompanyService(s).get(company)).custom_fields)


async def expect_invalid(
    factory: Factory, tenant: UUID, company: UUID, values: dict[str, Any], aud: Aud = ADMIN
) -> dict[str, str]:
    with pytest.raises(CustomFieldsInvalid) as exc:
        await write_company(factory, tenant, company, values, aud)
    return {e["loc"][-1]: e["code"] for e in exc.value.errors or ()}


# ------------------------------------------------------------------ akseptansi 1: 422 per field


async def test_invalid_values_rejected_422_with_message_per_field(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c = await new_company(factory, t)
    await define(factory, t, "sku", "text", config={"max_length": 5}, required=True)
    await define(factory, t, "qty", "integer", config={"min": 1, "max": 9})
    await define(factory, t, "price", "decimal", config={"scale": 2})
    await define(
        factory, t, "grade", "choice", config={"options": [{"value": "a", "label": {"id": "A"}}]}
    )
    codes = await expect_invalid(
        factory,
        t,
        c,
        {"sku": "terlalu panjang", "qty": 10, "price": "1.234", "grade": "z", "ghost": 1},
    )
    assert codes == {
        "sku": "max_length",
        "qty": "max",
        "price": "scale",
        "grade": "choice",
        "ghost": "unknown",
    }
    assert await expect_invalid(factory, t, c, {"qty": 1}) == {"sku": "required"}
    assert await stored(factory, t, c) == {}  # satu temuan menggagalkan seluruh tulisan

    # Rendering HTTP: 422 `custom_field.invalid`, pesan per field menurut Accept-Language.
    app = FastAPI()
    register_record_error_handlers(app)

    @app.post("/x")
    async def raise_it() -> None:
        await write_company(factory, t, c, {"sku": "terlalu panjang", "qty": "x"})

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        en = await client.post("/x", headers={"Accept-Language": "en"})
        idn = await client.post("/x")
    assert en.status_code == idn.status_code == 422
    body = en.json()
    assert body["code"] == "custom_field.invalid"
    assert body["errors"] == [
        {
            "loc": ["custom_fields", "qty"],
            "code": "type",
            "msg": "The value does not match the field type.",
        },
        {
            "loc": ["custom_fields", "sku"],
            "code": "max_length",
            "msg": "The text is longer than the maximum length.",
        },
    ]
    assert idn.json()["errors"][0]["msg"] == "Nilai tidak sesuai dengan tipe field."
    assert "terlalu panjang" not in en.text  # nilai input tidak dipantulkan

    ok = await write_company(factory, t, c, {"sku": " ab ", "qty": 3, "price": 7, "grade": "a"})
    assert ok == {"sku": "ab", "qty": 3, "price": "7.00", "grade": "a"}


async def test_patch_semantics_null_deletes_and_required_blocks(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c = await new_company(factory, t)
    await define(factory, t, "note", "text")
    await define(factory, t, "tag", "text")
    await write_company(factory, t, c, {"note": "a", "tag": "b"})
    assert await write_company(factory, t, c, {"note": "z"}) == {"note": "z", "tag": "b"}
    assert await write_company(factory, t, c, {"tag": None}) == {"note": "z"}
    # Menandai wajib pada data lama memblokir edit berikutnya sampai terisi (ADR 0014 §5).
    await define(factory, t, "must", "text", required=True)
    assert await expect_invalid(factory, t, c, {"note": "y"}) == {"must": "required"}
    assert (await write_company(factory, t, c, {"must": "ok"}))["must"] == "ok"


async def test_defaults_applied_on_create_only(factory: Factory, admin_engine: AsyncEngine) -> None:
    t = await new_tenant(admin_engine)
    await define(factory, t, "level", "integer", default_value=1, config={"max": 5})
    await define(factory, t, "active", "boolean", default_value=True)
    async with scope(factory, t) as s:
        c = await CompanyService(s).create(
            CompanyCreate(code="D", legal_name="PT D", custom_fields={"level": 4}), access=ADMIN
        )
        assert c.custom_fields == {"level": 4, "active": True}
    # default tidak di-backfill ke record lama
    await define(factory, t, "later", "text", default_value="x")
    assert "later" not in await stored(factory, t, c.id)
    with pytest.raises(DefinitionInvalid):  # default harus memenuhi aturan field sendiri
        await define(factory, t, "bad", "integer", default_value=9, config={"max": 5})


async def test_caller_without_access_cannot_pass_custom_fields(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    async with scope(factory, t) as s:
        with pytest.raises(ValueError, match="access"):
            await CompanyService(s).create(
                CompanyCreate(code="N", legal_name="PT N", custom_fields={"a": 1})
            )


# ------------------------------------------------------------------ akseptansi 2: isolasi tenant


async def test_custom_fields_isolated_between_tenants(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    a, b = await new_tenant(admin_engine), await new_tenant(admin_engine)
    ca, cb = await new_company(factory, a), await new_company(factory, b, "B")
    await define(factory, a, "secret", "text")
    await write_company(factory, a, ca, {"secret": "rahasia-A"})

    async with scope(factory, b, commit=False) as s:  # service: B tidak melihat definisi A
        svc = CustomFieldService(s)
        assert await svc.effective_fields("org.company", None) == {}
        assert await svc.describe("org.company", None, ADMIN) == []
        assert await svc.serialize("org.company", None, {"secret": "x"}, ADMIN) == {}
    codes = await expect_invalid(factory, b, cb, {"secret": "x"})
    assert codes == {"secret": "unknown"}

    async with scope(factory, b, commit=False) as s:  # RLS: baris definisi A tak terbaca B
        n = await s.scalar(text("SELECT count(*) FROM custom_field_definitions"))
        assert n == 0
        n = await s.scalar(text("SELECT count(*) FROM companies WHERE custom_fields ? 'secret'"))
        assert n == 0
    async with scope(factory, a, commit=False) as s:
        assert await s.scalar(text("SELECT count(*) FROM custom_field_definitions")) == 1

    # B tidak dapat mengambil definisi/company milik A (FK komposit + RLS).
    async with scope(factory, b) as s:
        with pytest.raises(RecordReferenceInvalid):
            await CustomFieldService(s).create_definition(
                DefinitionCreate(
                    model_key="org.branch",
                    field_key="x",
                    field_type="text",
                    company_id=ca,
                    label={"id": "X"},
                ),
                permissions=CONFIGURE,
                audience=ADMIN,
            )


async def test_relation_cross_tenant_scope_and_deleted_are_identical_errors(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    a, b = await new_tenant(admin_engine), await new_tenant(admin_engine)
    ca, cb = await new_company(factory, a), await new_company(factory, b, "B")
    c2 = await new_company(factory, a, "C2")
    br_a, br_b = await new_branch(factory, a, ca), await new_branch(factory, b, cb)
    br_other_company = await new_branch(factory, a, c2, "B2")
    await define(factory, a, "pic", "relation", config={"target_model": "org.branch"})
    await define(
        factory,
        a,
        "pic",
        "relation",
        model_key="org.warehouse",
        config={"target_model": "org.branch"},
    )
    ok = await write_company(factory, a, ca, {"pic": str(br_a)})
    assert ok == {"pic": str(br_a)}
    ghost = str(uuid7())
    for bad in (str(br_b), ghost):
        assert await expect_invalid(factory, a, ca, {"pic": bad}) == {"pic": "reference_invalid"}
    # target di luar scope actor = tak ada
    narrow = DataScope.from_rows([(ca, None, None)])
    async with scope(factory, a, data_scope=narrow, commit=False) as s:
        out = await CustomFieldService(s).serialize(
            "org.company", None, {"pic": str(br_other_company)}, ADMIN
        )
        assert out == {"pic": None}
        out = await CustomFieldService(s).serialize("org.company", None, {"pic": str(br_a)}, ADMIN)
        assert out == {"pic": str(br_a)}
    # target dihapus → tak valid
    async with scope(factory, a) as s:
        await BranchService(s).soft_delete(br_a, expected_version=1)
    assert await expect_invalid(factory, a, ca, {"pic": str(br_a)}) == {"pic": "reference_invalid"}
    with pytest.raises(DefinitionInvalid):
        await define(factory, a, "bad", "relation", config={"target_model": "iam.role"})


# ------------------------------------------------------------------ akseptansi 3: indeks GIN


async def test_filter_uses_gin_index_and_returns_matches(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    await define(factory, t, "color", "text", filterable=True)
    await define(
        factory,
        t,
        "tags",
        "multi_choice",
        filterable=True,
        config={
            "options": [{"value": "a", "label": {"id": "A"}}, {"value": "b", "label": {"id": "B"}}]
        },
    )
    await define(factory, t, "internal", "text")
    ids: dict[str, UUID] = {}
    for code, values in (
        ("R", {"color": "red", "tags": ["a", "b"]}),
        ("G", {"color": "green", "tags": ["b"]}),
        ("N", {}),
    ):
        ids[code] = await new_company(factory, t, code)
        if values:
            await write_company(factory, t, ids[code], values)

    async def find(filters: list[tuple[str, str, Any]]) -> set[str]:
        async with scope(factory, t, commit=False) as s:
            crit = await CustomFieldService(s).filter_criteria("org.company", None, filters, PLAIN)
            repo = TenantRepository[Company]
            repo = type("R", (TenantRepository,), {"model": Company})(s)  # type: ignore[assignment]
            rows = (await s.scalars(repo.select().where(crit))).all()
            return {r.code for r in rows}

    assert await find([("color", "eq", "red")]) == {"R"}
    assert await find([("color", "in", ["red", "green"])]) == {"R", "G"}
    assert await find([("tags", "contains", ["b"])]) == {"R", "G"}
    assert await find([("tags", "contains", "a"), ("color", "eq", "red")]) == {"R"}
    with pytest.raises(NotFilterable):
        await find([("internal", "eq", "x")])

    # EXPLAIN: filter memakai ix_companies_custom_fields. Data cukup banyak + ANALYZE agar planner
    # memilih GIN secara alami; seqscan dimatikan hanya sebagai penjaga determinisme.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO companies (id, tenant_id, code, legal_name, functional_currency, "
                "timezone, default_language, fiscal_year_start_month, custom_fields) "
                "SELECT gen_random_uuid(), :t, 'X' || g, 'PT X', 'IDR', 'Asia/Jakarta', 'id', 1, "
                "jsonb_build_object('color', 'c' || (g % 300)) FROM generate_series(1, 3000) g"
            ),
            {"t": t},
        )
        await conn.execute(text("ANALYZE companies"))
    # Di bawah RLS GIN tidak dipakai (`@>` bukan leakproof, ADR 0014 §6); indeks dibuktikan di
    # owner/superuser yang melewati RLS, dengan kriteria filter yang sama persis.
    async with scope(factory, t, commit=False) as s:
        crit = await CustomFieldService(s).filter_criteria(
            "org.company", None, [("color", "eq", "c5")], PLAIN
        )
    async with AsyncSession(admin_engine) as admin, admin.begin():
        with tenant_context(t):
            stmt = sa.select(Company.id).where(Company.tenant_id == t, crit)
            await admin.execute(text("SET LOCAL enable_seqscan = off"))
            plan = "\n".join(row[0] for row in (await admin.execute(Explain(stmt))).all())
    assert "Bitmap Index Scan on ix_companies_custom_fields" in plan, plan
    async with admin_engine.begin() as conn:
        for sql in ("UPDATE companies SET deleted_at = now()", "DELETE FROM companies"):
            await conn.execute(text(f"{sql} WHERE tenant_id = :t AND code LIKE 'X%'"), {"t": t})


# ------------------------------------------------------------------ visibilitas per role


async def test_role_visibility_and_editability(factory: Factory, admin_engine: AsyncEngine) -> None:
    t = await new_tenant(admin_engine)
    c = await new_company(factory, t)
    finance, sales = uuid7(), uuid7()
    fin, sal = Aud(frozenset({finance})), Aud(frozenset({sales}))
    await define(
        factory,
        t,
        "cost",
        "money",
        config={"currency": "IDR"},
        visible_role_ids=[finance],
        filterable=True,
    )
    await define(factory, t, "note", "text", editable_role_ids=[finance])
    await define(factory, t, "open", "text", required=True)

    await write_company(factory, t, c, {"cost": {"amount": "10"}, "note": "n", "open": "o"}, fin)
    # sales: tak melihat/mengubah `cost` (= key tak dikenal); melihat `note` tapi tak bisa edit
    assert await expect_invalid(factory, t, c, {"cost": {"amount": "1"}}, sal) == {
        "cost": "unknown"
    }
    assert await expect_invalid(factory, t, c, {"note": "x"}, sal) == {"note": "unknown"}
    await write_company(factory, t, c, {"open": "baru"}, sal)
    assert (await stored(factory, t, c))["cost"] == {
        "amount": "10.00",
        "currency": "IDR",
    }  # tersembunyi dipertahankan

    async with scope(factory, t, commit=False) as s:
        svc = CustomFieldService(s)
        data = await stored(factory, t, c)
        assert set(await svc.serialize("org.company", None, data, sal)) == {"note", "open"}
        assert set(await svc.serialize("org.company", None, data, fin)) == {"cost", "note", "open"}
        assert set(await svc.serialize("org.company", None, data, ADMIN)) == {
            "cost",
            "note",
            "open",
        }
        assert [f["key"] for f in await svc.describe("org.company", None, sal)] == ["note", "open"]
        by_key = {f["key"]: f for f in await svc.describe("org.company", None, fin)}
        assert by_key["cost"]["editable"] and by_key["open"]["editable"]
        assert not {f["key"]: f for f in await svc.describe("org.company", None, sal)}["note"][
            "editable"
        ]
        with pytest.raises(NotFilterable):  # field tersembunyi tidak dapat difilter
            await svc.filter_criteria("org.company", None, [("cost", "eq", {"amount": "10"})], sal)
        await svc.filter_criteria("org.company", None, [("cost", "eq", {"amount": "10"})], fin)
    # required hanya ditagih untuk field yang dapat diedit actor
    await define(factory, t, "fin_only", "text", required=True, editable_role_ids=[finance])
    await write_company(factory, t, c, {"open": "lagi"}, sal)  # tidak diblok `fin_only`
    assert await expect_invalid(factory, t, c, {"open": "lagi"}, fin) == {"fin_only": "required"}
    # role usang (terhapus) hanya berarti tak ada yang cocok; tidak error
    await define(factory, t, "ghost_role", "text", visible_role_ids=[uuid7()])


# ------------------------------------------------------------------ override company vs tenant


async def test_company_override_and_type_consistency(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c1 = await new_company(factory, t, "C1")
    c2 = await new_company(factory, t, "C2")
    b1, b2 = await new_branch(factory, t, c1, "B1"), await new_branch(factory, t, c2, "B2")
    mk = {"model_key": "org.branch"}
    await define(factory, t, "zone", "text", **mk, label={"id": "Zona"})
    await define(
        factory,
        t,
        "zone",
        "text",
        **mk,
        company_id=c1,
        label={"id": "Wilayah"},
        required=True,
        config={"max_length": 3},
    )
    async with scope(factory, t, commit=False) as s:
        svc = CustomFieldService(s)
        assert (await svc.effective_fields("org.branch", c1))["zone"].label == {"id": "Wilayah"}
        assert (await svc.effective_fields("org.branch", c1))["zone"].required
        assert (await svc.effective_fields("org.branch", c2))["zone"].label == {"id": "Zona"}
        assert not (await svc.effective_fields("org.branch", None))["zone"].required
    # company 1: override mewajibkan & membatasi 3 karakter; company 2 tetap aturan tenant
    async with scope(factory, t) as s:
        with pytest.raises(CustomFieldsInvalid) as exc:
            await BranchService(s).update(
                b1, BranchUpdate(custom_fields={}), expected_version=1, access=ADMIN
            )
        assert exc.value.errors == ({"loc": ["custom_fields", "zone"], "code": "required"},)
    async with scope(factory, t) as s:
        await BranchService(s).update(
            b1, BranchUpdate(custom_fields={"zone": "ab"}), expected_version=1, access=ADMIN
        )
        await BranchService(s).update(
            b2,
            BranchUpdate(custom_fields={"zone": "panjang sekali"}),
            expected_version=1,
            access=ADMIN,
        )
    # nonaktifkan field untuk satu company lewat override `active=False`
    await define(factory, t, "zone", "text", **mk, company_id=c2, active=False)
    async with scope(factory, t, commit=False) as s:
        assert "zone" not in await CustomFieldService(s).effective_fields("org.branch", c2)
        assert "zone" in await CustomFieldService(s).effective_fields("org.branch", c1)
    # tipe harus sama dalam tenant; model tanpa kolom company hanya menerima definisi tenant
    with pytest.raises(TypeMismatch):
        await define(factory, t, "zone", "integer", **mk)  # tenant: tipe berbeda dari yang aktif
    with pytest.raises(TypeMismatch):
        await define(factory, t, "zone", "integer", **mk, company_id=c2)
    with pytest.raises(DefinitionInvalid):
        await define(factory, t, "x", "text", company_id=c1)  # org.company tak punya company_id
    with pytest.raises(CodeConflict):  # unik (model, key, company) aktif
        await define(factory, t, "zone", "text", **mk, company_id=c1)
    # relation: target_model harus sama antar override
    await define(factory, t, "rel", "relation", **mk, config={"target_model": "org.branch"})
    with pytest.raises(TypeMismatch):
        await define(
            factory,
            t,
            "rel",
            "relation",
            **mk,
            company_id=c1,
            config={"target_model": "org.warehouse"},
        )


# ------------------------------------------------------------------ key terhapus dicadangkan


async def test_deleted_key_is_reserved_and_data_survives(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c = await new_company(factory, t)
    d = await define(factory, t, "ref", "text")
    await write_company(factory, t, c, {"ref": "ABC"})
    async with scope(factory, t) as s:
        await CustomFieldService(s).delete_definition(
            d, expected_version=1, permissions=CONFIGURE, audience=ADMIN
        )
    async with scope(factory, t, commit=False) as s:  # nilai tetap di JSONB, tak diserialisasi
        svc = CustomFieldService(s)
        assert (await CompanyService(s).get(c)).custom_fields == {"ref": "ABC"}
        assert await svc.serialize("org.company", None, {"ref": "ABC"}, ADMIN) == {}
        with pytest.raises(NotFilterable):  # key terhapus tak dapat difilter
            await svc.filter_criteria("org.company", None, [("ref", "eq", "ABC")], ADMIN)
    assert await expect_invalid(factory, t, c, {"ref": "X"}) == {"ref": "unknown"}
    with pytest.raises(KeyReserved):
        await define(factory, t, "ref", "integer")
    await define(factory, t, "ref", "text")  # tipe sama → pulih
    async with scope(factory, t, commit=False) as s:
        out = await CustomFieldService(s).serialize("org.company", None, {"ref": "ABC"}, ADMIN)
        assert out == {"ref": "ABC"}
    # tabel definisi tidak dapat dihapus oleh role runtime
    async with scope(factory, t, commit=False) as s:
        with pytest.raises(Exception, match="permission denied"):
            await s.execute(text("DELETE FROM custom_field_definitions"))


# ------------------------------------------------------------------ batas jumlah/ukuran


async def test_limits_on_definition_count_and_value_size(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c = await new_company(factory, t)
    async with scope(factory, t) as s:
        svc = CustomFieldService(s)
        for i in range(MAX_DEFINITIONS_PER_MODEL):
            await svc.create_definition(
                DefinitionCreate(
                    model_key="org.company",
                    field_key=f"f{i}",
                    field_type="text",
                    label={"id": f"F{i}"},
                    config={"max_length": 4000},
                ),
                permissions=CONFIGURE,
                audience=ADMIN,
            )
        with pytest.raises(LimitExceeded):
            await svc.create_definition(
                DefinitionCreate(
                    model_key="org.company", field_key="extra", field_type="text", label={"id": "E"}
                ),
                permissions=CONFIGURE,
                audience=ADMIN,
            )
    # 5 x 4000 karakter > 16 KB
    big = {f"f{i}": "x" * 4000 for i in range(5)}
    codes = await expect_invalid(factory, t, c, big)
    assert codes == {"custom_fields": "too_large"}
    assert len(await write_company(factory, t, c, {f"f{i}": "x" * 4000 for i in range(4)})) == 4
    flood = {f"f{i}": "x" for i in range(MAX_DEFINITIONS_PER_MODEL)} | {
        f"g{i}": 1 for i in range(5)
    }
    assert await expect_invalid(factory, t, c, flood) == {"custom_fields": "too_large"}


# ------------------------------------------------------------------ definisi: CRUD & kebijakan


async def test_definition_authorization_immutability_and_validation(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c = await new_company(factory, t)
    d = await define(factory, t, "name", "text", tab="Umum", sort_order=2)
    async with scope(factory, t) as s:
        svc = CustomFieldService(s)
        data = DefinitionCreate(
            model_key="org.company", field_key="n2", field_type="text", label={"id": "N"}
        )
        with pytest.raises(PermissionDenied):
            await svc.create_definition(data, permissions={"core.fields.view"}, audience=ADMIN)
        with pytest.raises(ModelInvalid):
            await svc.create_definition(
                data.model_copy(update={"model_key": "iam.role"}),
                permissions=CONFIGURE,
                audience=ADMIN,
            )
        for bad in (
            {"field_key": "Bad-Key"},
            {"field_type": "json"},
            {"label": {"en": "no id"}},
            {"label": {"id": "x" * 121}},
            {"config": {"regex": ".*"}},
        ):
            with pytest.raises(DefinitionInvalid):
                await svc.create_definition(
                    data.model_copy(update=bad), permissions=CONFIGURE, audience=ADMIN
                )
        with pytest.raises(DefinitionInvalid):  # file tak boleh wajib
            await svc.create_definition(
                data.model_copy(update={"field_type": "file", "required": True}),
                permissions=CONFIGURE,
                audience=ADMIN,
            )
    narrow = DataScope.from_rows([(c, None, None)])
    async with scope(
        factory, t, data_scope=narrow
    ) as s:  # admin company: tak boleh definisi tenant
        with pytest.raises(ScopeDenied):
            await CustomFieldService(s).create_definition(
                DefinitionCreate(
                    model_key="org.company", field_key="n3", field_type="text", label={"id": "N"}
                ),
                permissions=CONFIGURE,
                audience=ADMIN,
            )
        with pytest.raises(CompanyAccessDenied):
            await CustomFieldService(s).create_definition(
                DefinitionCreate(
                    model_key="org.branch",
                    field_key="n3",
                    field_type="text",
                    label={"id": "N"},
                    company_id=uuid7(),
                ),
                permissions=CONFIGURE,
                audience=ADMIN,
            )
        await CustomFieldService(s).create_definition(
            DefinitionCreate(
                model_key="org.branch",
                field_key="n3",
                field_type="text",
                label={"id": "N"},
                company_id=c,
            ),
            permissions=CONFIGURE,
            audience=ADMIN,
        )
    async with scope(factory, t) as s:
        svc = CustomFieldService(s)
        row = await svc.update_definition(
            d,
            DefinitionUpdate(label={"id": "Nama"}, sort_order=5, required=True),
            expected_version=1,
            permissions=CONFIGURE,
            audience=ADMIN,
        )
        assert (row.label, row.sort_order, row.required, row.version) == (
            {"id": "Nama"},
            5,
            True,
            2,
        )
        assert row.tab == "Umum"  # tak dikirim = tetap
        with pytest.raises(ValidationError):  # immutable: `extra=forbid`
            DefinitionUpdate(field_type="integer")  # type: ignore[call-arg]
        with pytest.raises(PermissionDenied):
            await svc.update_definition(
                d, DefinitionUpdate(), expected_version=2, permissions=set(), audience=ADMIN
            )
        with pytest.raises(RecordNotFound):
            await svc.update_definition(
                uuid7(),
                DefinitionUpdate(),
                expected_version=1,
                permissions=CONFIGURE,
                audience=ADMIN,
            )


# ------------------------------------------------------------------ file & guard repository


async def test_file_field_requires_ready_attachment_of_this_record(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c, other = await new_company(factory, t), await new_company(factory, t, "O")
    await define(factory, t, "doc", "file")

    async def attach(parent: UUID, status: str = STATUS_READY) -> UUID:
        async with scope(factory, t) as s:
            att = Attachment(
                parent_model="org.company",
                parent_id=parent,
                storage_key=f"k/{uuid7()}",
                filename="a.pdf",
                size_bytes=1,
                content_type="application/pdf" if status == STATUS_READY else None,
                sha256="0" * 64 if status == STATUS_READY else None,
                uploaded_by=uuid7(),
                status=status,
            )
            s.add(att)
            await s.flush()
            return att.id

    good, foreign, pending = await attach(c), await attach(other), await attach(c, "pending")
    for bad in (foreign, pending, uuid7()):
        assert await expect_invalid(factory, t, c, {"doc": str(bad)}) == {
            "doc": "reference_invalid"
        }
    assert await write_company(factory, t, c, {"doc": str(good)}) == {"doc": str(good)}
    # saat create belum ada record → tak ada lampiran sah
    async with scope(factory, t) as s:
        with pytest.raises(CustomFieldsInvalid):
            await CompanyService(s).create(
                CompanyCreate(code="NEW", legal_name="PT", custom_fields={"doc": str(good)}),
                access=ADMIN,
            )


async def test_repository_rejects_raw_custom_fields(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c = await new_company(factory, t)
    async with scope(factory, t) as s:
        repo = type("R", (TenantRepository,), {"model": Company})(s)
        with pytest.raises(ValueError, match="prepare_write"):
            await repo.update(c, {"custom_fields": {"x": 1}}, expected_version=1)
    assert await stored(factory, t, c) == {}


async def test_definitions_are_audited_and_not_orphan_visible(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    await define(factory, t, "audited", "text")
    async with AsyncSession(admin_engine) as s:
        n = await s.scalar(
            text(
                "SELECT count(*) FROM audit_log WHERE tenant_id = :t "
                "AND entity_type = 'custom_field_definitions'"
            ),
            {"t": t},
        )
    assert n == 1
    assert sa.inspect(Branch).local_table.name == "branches"


async def test_relation_requires_same_company_for_company_scoped_records(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    from app.modules.org.schemas import WarehouseCreate
    from app.modules.org.services import WarehouseService

    t = await new_tenant(admin_engine)
    c1, c2 = await new_company(factory, t, "C1"), await new_company(factory, t, "C2")
    b1, b2 = await new_branch(factory, t, c1, "B1"), await new_branch(factory, t, c2, "B2")
    target = {"target_model": "org.branch"}
    await define(factory, t, "pic", "relation", model_key="org.warehouse", config=target)
    async with scope(factory, t) as s:
        ok = await WarehouseService(s).create(
            WarehouseCreate(company_id=c1, code="W1", name="G", custom_fields={"pic": str(b1)}),
            access=ADMIN,
        )
        assert ok.custom_fields == {"pic": str(b1)}
    async with scope(factory, t) as s:
        with pytest.raises(CustomFieldsInvalid) as exc:
            await WarehouseService(s).create(
                # cabang company lain
                WarehouseCreate(company_id=c1, code="W2", name="G", custom_fields={"pic": str(b2)}),
                access=ADMIN,
            )
        assert exc.value.errors == ({"loc": ["custom_fields", "pic"], "code": "reference_invalid"},)


async def test_filter_without_company_respects_company_overrides(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c1 = await new_company(factory, t, "C1")
    mk = {"model_key": "org.branch"}
    await define(factory, t, "zone", "text", **mk, filterable=True)
    await define(factory, t, "open", "text", **mk, filterable=True)
    async with scope(factory, t, commit=False) as s:  # belum ada override: boleh
        await CustomFieldService(s).filter_criteria(
            "org.branch", None, [("zone", "eq", "a")], PLAIN
        )
    await define(factory, t, "zone", "text", **mk, company_id=c1, filterable=False)
    async with scope(factory, t, commit=False) as s:
        svc = CustomFieldService(s)
        with pytest.raises(NotFilterable):  # override company menutup filter key itu
            await svc.filter_criteria("org.branch", None, [("zone", "eq", "a")], PLAIN)
        await svc.filter_criteria("org.branch", None, [("open", "eq", "a")], PLAIN)
        with pytest.raises(NotFilterable):
            await svc.filter_criteria("org.branch", c1, [("zone", "eq", "a")], PLAIN)


async def test_definition_reads_and_writes_respect_company_scope(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    c1, c2 = await new_company(factory, t, "C1"), await new_company(factory, t, "C2")
    mk = {"model_key": "org.branch"}
    d_t = await define(factory, t, "k", "text", **mk)
    d1 = await define(factory, t, "k", "text", **mk, company_id=c1)
    d2 = await define(factory, t, "k", "text", **mk, company_id=c2, label={"id": "RAHASIA"})
    narrow = DataScope.from_rows([(c1, None, None)])
    async with scope(factory, t, data_scope=narrow) as s:
        svc = CustomFieldService(s)
        assert (await svc.get_definition(d1, permissions=CONFIGURE)).id == d1
        assert (await svc.get_definition(d_t, permissions=CONFIGURE)).id == d_t
        with pytest.raises(RecordNotFound):
            await svc.get_definition(d2, permissions=CONFIGURE)
        with pytest.raises(RecordNotFound):  # identik dengan id yang tidak ada
            await svc.update_definition(
                d2,
                DefinitionUpdate(sort_order=1),
                expected_version=1,
                permissions=CONFIGURE,
                audience=ADMIN,
            )
        with pytest.raises(RecordNotFound):
            await svc.delete_definition(
                d2, expected_version=1, permissions=CONFIGURE, audience=ADMIN
            )
        with pytest.raises(PermissionDenied):  # izin dicek sebelum keberadaan
            await svc.delete_definition(
                uuid7(), expected_version=1, permissions=set(), audience=ADMIN
            )
        eff = await svc.effective_fields("org.branch", c2)
        assert eff["k"].label != {"id": "RAHASIA"}  # override company luar scope tak termuat


async def test_definition_quota_is_per_level(factory: Factory, admin_engine: AsyncEngine) -> None:
    t = await new_tenant(admin_engine)
    c1, c2 = await new_company(factory, t, "C1"), await new_company(factory, t, "C2")

    async def fill(company: UUID | None, prefix: str, n: int) -> None:
        async with scope(factory, t) as s:
            for i in range(n):
                await CustomFieldService(s).create_definition(
                    DefinitionCreate(
                        model_key="org.branch",
                        field_key=f"{prefix}{i}",
                        field_type="boolean",
                        label={"id": "x"},
                        company_id=company,
                    ),
                    permissions=CONFIGURE,
                    audience=ADMIN,
                )

    await fill(c1, "a", MAX_DEFINITIONS_PER_MODEL)  # company 1 penuh
    await fill(c2, "b", 1)  # company 2 tak terdampak
    await fill(None, "t", 1)  # level tenant terpisah
    with pytest.raises(LimitExceeded):
        await fill(c1, "z", 1)


async def test_company_relation_must_be_own_company(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    ca, cb = await new_company(factory, t, "A"), await new_company(factory, t, "B")
    await define(factory, t, "parent", "relation", config={"target_model": "org.company"})
    assert await write_company(factory, t, ca, {"parent": str(ca)}) == {"parent": str(ca)}
    assert await expect_invalid(factory, t, ca, {"parent": str(cb)}) == {
        "parent": "reference_invalid"
    }


async def test_filter_values_are_length_bounded(
    factory: Factory, admin_engine: AsyncEngine
) -> None:
    t = await new_tenant(admin_engine)
    await define(factory, t, "txt", "text", filterable=True)
    await define(
        factory,
        t,
        "ch",
        "choice",
        filterable=True,
        config={"options": [{"value": "a", "label": {"id": "A"}}]},
    )
    async with scope(factory, t, commit=False) as s:
        svc = CustomFieldService(s)
        for key, big in (("txt", "x" * 4001), ("ch", "a" * 65)):
            with pytest.raises(CustomFieldsInvalid):
                await svc.filter_criteria("org.company", None, [(key, "eq", big)], PLAIN)
        await svc.filter_criteria("org.company", None, [("txt", "eq", "x" * 4000)], PLAIN)
