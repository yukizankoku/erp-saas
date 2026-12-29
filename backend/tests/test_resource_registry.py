"""Registry sumber daya & lapisan CRUD bersama (ADR 0021): pagar untuk modul baru."""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

import app.main  # noqa: F401  # memuat semua modul
from app.framework.errors import RecordReferenceInvalid
from app.framework.resource import ResourceService
from app.framework.resource_registry import (
    Resource,
    ResourceRegistry,
    check_references,
    references_of,
    resources,
)
from app.framework.resource_schemas import CleanInput
from app.framework.scope import scope_columns
from app.framework.ui_meta import FieldUI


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


def _resource(key: str = "test.item", **changes: Any) -> Resource:
    class Update(BaseModel):
        name: str | None = None

    model = type(
        "Item",
        (),
        {
            "__ui__": SimpleNamespace(key="test.item", update_schema=Update, fields={}),
            "__scope_columns__": {"company": "company_id"},
            "company_id": None,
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

    ui = SimpleNamespace(key="test.item", update_schema=MovesCompany, fields={})
    with pytest.raises(ValueError, match="updatable"):
        registry.register(_resource(__ui__=ui))
    registry.register(_resource())
    with pytest.raises(ValueError, match="already registered"):
        registry.register(_resource())


async def test_reference_must_exist_and_share_the_company(monkeypatch: pytest.MonkeyPatch) -> None:
    ours, theirs = uuid4(), uuid4()
    found: dict[UUID, Any] = {
        (shared := uuid4()): SimpleNamespace(),  # target tanpa company
        (same := uuid4()): SimpleNamespace(company_id=ours),
        (other := uuid4()): SimpleNamespace(company_id=theirs),
    }

    class Repository:
        def __init__(self, _: object) -> None: ...

        async def get(self, target_id: UUID) -> Any:
            return found.get(target_id)

    target = SimpleNamespace(repository=Repository)
    monkeypatch.setattr(resources, "require", lambda key: target)
    fields = {"target_id": FieldUI(ref="test.target"), "name": FieldUI()}
    model = type("Item", (), {"__ui__": SimpleNamespace(fields=fields)})
    session = cast(AsyncSession, None)

    for value, company in ((None, ours), (shared, ours), (shared, None), (same, ours)):
        await check_references(session, model, {"target_id": value}, company)
    await check_references(session, model, {}, ours)  # kolom yang tidak berubah tidak diperiksa
    for value, company in ((uuid4(), ours), (other, ours), (same, None)):
        with pytest.raises(RecordReferenceInvalid):
            await check_references(session, model, {"target_id": value}, company)


def test_text_inside_lists_is_checked() -> None:
    class Tagged(CleanInput):
        tags: list[str]

    assert Tagged(tags=[" a "]).tags == ["a"]
    for bad in ("a\x00", "\ud800"):
        with pytest.raises(ValidationError):
            Tagged(tags=["ok", bad])
