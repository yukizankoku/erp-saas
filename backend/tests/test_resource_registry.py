"""Registry sumber daya & lapisan CRUD bersama (ADR 0021): pagar untuk modul baru."""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession

import app.main  # noqa: F401  # memuat semua modul
from app.framework.approval import ApprovalSpec
from app.framework.document_lines import line_parent_column
from app.framework.errors import RecordReferenceInvalid
from app.framework.recycle import record_models
from app.framework.resource import ResourceService
from app.framework.resource_registry import (
    Resource,
    ResourceRegistry,
    check_references,
    line_references,
    references_of,
    resources,
)
from app.framework.resource_schemas import CleanInput
from app.framework.scope import scope_columns
from app.framework.ui_meta import FieldUI, lines_of


def _subclasses(cls: type) -> Iterator[type]:
    for sub in cls.__subclasses__():
        yield sub
        yield from _subclasses(sub)


def test_every_module_service_is_registered_and_its_references_resolve() -> None:
    services = {s for s in _subclasses(ResourceService) if s.__module__.startswith("app.")}
    registered = {resources.require(k).service for k in resources}
    assert services <= registered
    for key in resources:
        resource = resources.require(key)
        assert hasattr(resource.model, "code"), key  # kunci pencocok impor
        for column, target in references_of(resource.model).items():
            assert resources.require(target), f"{key}.{column}"
        if hasattr(resource.model, "company_id"):
            assert scope_columns(resource.model)["company"] == "company_id", key


# FK ke sumber daya terdaftar yang sengaja tidak menahan penghapusan (`used_by`, #320): pengaturan,
# yang diam selama targetnya di Recycle Bin dan berlaku lagi setelah dipulihkan.
NOT_BLOCKING = {
    ("accounting_account_roles", "company_id"),
    ("accounting_account_roles", "account_id"),
    ("accounting_period_locks", "company_id"),
    ("approval_flows", "company_id"),
    ("custom_field_definitions", "company_id"),
    ("exchange_rates", "company_id"),
    ("iam_membership_scopes", "branch_id"),
    ("iam_membership_scopes", "company_id"),
    ("iam_membership_scopes", "warehouse_id"),
    ("number_series", "branch_id"),
    ("number_series", "company_id"),
    ("tenant_modules", "company_id"),
    # Jurnal belum punya endpoint (#425): perusahaan dan akunnya baru tertahan saat purge.
    ("accounting_journals", "company_id"),
    ("accounting_journal_lines", "account_id"),
    ("approval_requests", "company_id"),  # bukan pengaturan: tertahan lewat dokumennya sendiri
}


def test_every_reference_to_a_registered_record_blocks_its_deletion() -> None:
    """Tabel dengan FK ke sumber daya terdaftar harus terdaftar juga, dengan `FieldUI(ref=...)`;
    kalau tidak, datanya bisa menunjuk record yang sudah dihapus tanpa peringatan apa pun."""
    keys = {resources.require(key).model.__tablename__: key for key in resources}
    counted = {
        (resources.require(key).model.__tablename__, column, target)
        for key in resources
        for column, target in references_of(resources.require(key).model).items()
    }
    # Baris dokumen (ADR 0024): rujukannya diperiksa `used_by`; FK ke dokumennya ikut terhapus.
    for key in resources:
        model = resources.require(key).model
        if (lines := lines_of(model)) is None:
            continue
        line = record_models()[lines.table]
        counted |= {(lines.table, c, target) for c, target in line_references(model).items()}
        counted.add((lines.table, line_parent_column(model, line), key))
    unseen = {
        (name, element.parent.name)
        for name, model in record_models().items()
        for constraint in sa_inspect(model).local_table.foreign_key_constraints
        for element in constraint.elements
        if constraint.referred_table.name in keys
        and element.column.name == "id"
        and (name, element.parent.name, keys[constraint.referred_table.name]) not in counted
    }
    assert unseen == NOT_BLOCKING


def _ui(update: type[BaseModel], **fields: FieldUI) -> SimpleNamespace:
    return SimpleNamespace(
        key="test.item", create_schema=update, update_schema=update, fields=fields
    )


def _resource(key: str = "test.item", **changes: Any) -> Resource:
    class Update(BaseModel):
        name: str | None = None

    columns = {} if changes.pop("company", True) is False else {"company_id": None}
    model = type(
        "Item",
        (),
        columns
        | {
            "__ui__": _ui(Update),
            "__scope_columns__": {"company": "company_id"},
        }
        | changes,
    )
    repository = type("Repository", (), {"model": model})
    return Resource(key, type("Service", (), {"repository": repository}), {})


def test_registry_rejects_unsafe_resources() -> None:
    registry = ResourceRegistry()
    with pytest.raises(LookupError):
        registry.require("test.item")
    with pytest.raises(ValueError, match="must equal"):
        registry.register(_resource("test.other"))
    for columns in ({}, {"branch": "branch_id"}, {"company": "id"}):
        with pytest.raises(ValueError, match="__scope_columns__"):
            registry.register(_resource(__scope_columns__=columns))

    class MovesCompany(BaseModel):
        company_id: UUID | None = None

    with pytest.raises(ValueError, match="updatable"):
        registry.register(_resource(__ui__=_ui(MovesCompany)))
    # Cabang/gudang yang tidak dipetakan ikut terbaca pengguna ber-scope satu cabang.
    for dimension in ("branch", "warehouse"):
        with pytest.raises(ValueError, match=f"map {dimension}"):
            registry.register(_resource(**{f"{dimension}_id": None}))
    with pytest.raises(ValueError, match="needs a company"):
        registry.register(
            _resource(__scope_columns__={"branch": "branch_id"}, branch_id=None, company=False)
        )

    class Links(BaseModel):
        parent_id: UUID | None = None

    link = SimpleNamespace(
        foreign_key_constraints=[SimpleNamespace(column_keys=["tenant_id", "parent_id"])]
    )
    with pytest.raises(ValueError, match="parent_id"):
        registry.register(_resource(__ui__=_ui(Links), __table__=link))
    ResourceRegistry().register(
        _resource(__ui__=_ui(Links, parent_id=FieldUI(ref="test.item")), __table__=link)
    )
    # Persetujuan: kunci dan company pasti, status hanya ditulis engine.
    own, other = ApprovalSpec("test.item"), ApprovalSpec("test.other")

    class Status(BaseModel):
        approval_status: str | None = None

    for bad in (
        {"__approval__": other},
        {"__approval__": own, "company": False, "__scope_columns__": {}},
        {"__approval__": own, "__ui__": _ui(Status)},
    ):
        with pytest.raises(ValueError, match="approval"):
            registry.register(_resource(**bad))
    registry.register(_resource(__approval__=own))
    with pytest.raises(ValueError, match="already registered"):
        registry.register(_resource())


def test_a_reference_to_branch_data_needs_the_branch_scope() -> None:
    """Berlaku juga untuk kolom cabang dengan nama lain, mis. `home_branch_id`."""

    def add(registry: ResourceRegistry, key: str, scoped: dict[str, str], **refs: str) -> None:
        ui = _ui(BaseModel, **{c: FieldUI(ref=target) for c, target in refs.items()})
        ui.key = key
        columns = dict.fromkeys(scoped.values()) | {"company_id": None}
        registry.register(_resource(key, __ui__=ui, __scope_columns__=scoped, **columns))

    company, branch = {"company": "company_id"}, {"branch": "branch_id"}
    for scoped, column, accepted in (
        (company, "customer_id", False),
        (company, "home_branch_id", False),
        (company | branch, "customer_id", True),
        (company | {"branch": "home_branch_id"}, "home_branch_id", True),
    ):
        registry = ResourceRegistry()
        add(registry, "test.customer", company | branch)
        add(registry, "test.item", scoped, **{column: "test.customer"})
        if accepted:
            registry.check()
        else:
            with pytest.raises(ValueError, match="limited by"):
                registry.check()


async def test_reference_must_exist_and_share_the_company(monkeypatch: pytest.MonkeyPatch) -> None:
    ours, theirs = uuid4(), uuid4()

    class Owned(SimpleNamespace):
        __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}

    class Company(SimpleNamespace):
        __scope_columns__: ClassVar[dict[str, str]] = {"company": "id"}

    found: dict[UUID, Any] = {
        (shared := uuid4()): SimpleNamespace(),  # target tanpa company
        (same := uuid4()): Owned(company_id=ours),
        (other := uuid4()): Owned(company_id=theirs),
        ours: Company(id=ours),
        theirs: Company(id=theirs),
    }

    class Repository:
        def __init__(self, _: object) -> None: ...

        async def referenced(self, target_id: UUID) -> Any:
            return found.get(target_id)

    target = SimpleNamespace(repository=Repository)
    monkeypatch.setattr(resources, "require", lambda key: target)
    fields = {"target_id": FieldUI(ref="test.target"), "name": FieldUI()}
    model = type("Item", (), {"__ui__": SimpleNamespace(fields=fields)})
    session = cast(AsyncSession, None)

    allowed = ((None, ours), (shared, ours), (shared, None), (same, ours), (ours, ours))
    for value, company in allowed:
        await check_references(session, model, {"target_id": value}, company)
    await check_references(session, model, {}, ours)  # kolom yang tidak berubah tidak diperiksa
    refused = ((uuid4(), ours), (other, ours), (same, None), (theirs, ours), (ours, None))
    for value, company in refused:
        with pytest.raises(RecordReferenceInvalid):
            await check_references(session, model, {"target_id": value}, company)


def test_text_inside_lists_is_checked() -> None:
    class Tagged(CleanInput):
        tags: list[str]

    assert Tagged(tags=[" a "]).tags == ["a"]
    for bad in ("a\x00", "\ud800"):
        with pytest.raises(ValidationError):
            Tagged(tags=["ok", bad])


def test_numbered_record_needs_a_company_and_an_optional_code() -> None:
    class Required(BaseModel):
        code: str

    class Optional(BaseModel):
        code: str | None = None

    def resource(schema: type[BaseModel], **changes: Any) -> Resource:
        made = _resource(**changes)
        made.model.__numbered__ = True
        made.model.__ui__.create_schema = schema
        return made

    with pytest.raises(ValueError, match="must be optional"):
        ResourceRegistry().register(resource(Required))
    with pytest.raises(ValueError, match="numbered record needs a company"):
        ResourceRegistry().register(resource(Optional, company=False, __scope_columns__={}))
    ResourceRegistry().register(resource(Optional))
