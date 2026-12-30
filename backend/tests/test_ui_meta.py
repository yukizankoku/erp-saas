"""Meta-test & snapshot deklarasi `__ui__` (UI-META-1, ADR 0019 §1). Tanpa database."""

import json
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID

import pytest
import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy import Index, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import app.main  # noqa: F401  (mengimpor semua model & permission modul)
from app.core.iam.registry import registry as permission_registry
from app.framework.ui_meta import (
    FIELD_TYPES,
    Endpoints,
    ModelUI,
    build_meta,
    ui_declarations,
    ui_models,
    validate_model_ui,
    validate_registry,
)

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = Path(__file__).parent / "snapshots"
CATALOGS = {
    lang: set(json.loads((ROOT / f"packages/i18n/src/locales/{lang}.json").read_text("utf-8")))
    for lang in ("id", "en")
}
FULL = frozenset(f"org.company.{a}" for a in ("view", "create", "edit", "delete", "export"))
NO_EDIT = frozenset({"org.company.view"})


# ------------------------------------------------------------------ snapshot


@pytest.mark.parametrize(
    ("name", "perms"), [("org.company.full", FULL), ("org.company.view_only", NO_EDIT)]
)
def test_company_meta_snapshot(name: str, perms: frozenset[str]) -> None:
    meta = build_meta("org.company", perms)
    path = SNAPSHOT_DIR / f"{name}.json"
    expected = json.loads(path.read_text("utf-8"))
    assert meta == expected


def test_company_actions_follow_permissions() -> None:
    full = build_meta("org.company", FULL)["actions"]
    assert full["create"] and full["edit"] and full["delete"] and full["export"]
    assert full["import"] is False and full["print"] is False  # tak terdaftar -> false
    ro = build_meta("org.company", NO_EDIT)["actions"]
    assert not any(ro.values())


def test_company_never_exposes_system_or_internal_columns() -> None:
    keys = {f["key"] for f in build_meta("org.company", FULL)["fields"]}
    assert not keys & {
        "id", "tenant_id", "deleted_at", "deleted_by", "delete_batch_id", "custom_fields",
        "version", "logo_key", "settings",
    }  # fmt: skip
    assert {"code", "legal_name", "npwp", "default_language", "created_at"} <= keys


def test_company_derivations() -> None:
    fields = {f["key"]: f for f in build_meta("org.company", FULL)["fields"]}
    assert fields["code"]["required"] and fields["code"]["maxLength"] == 32
    assert fields["default_language"]["type"] == "select"
    assert [o["value"] for o in fields["default_language"]["options"]] == ["id", "en"]
    assert fields["default_language"]["groupable"] is True  # filterable select -> groupable
    assert fields["fiscal_year_start_month"]["type"] == "number"
    assert fields["created_at"]["type"] == "datetime" and fields["created_at"]["readOnly"]
    # redaksi audit: tak pernah searchable/sortable/groupable
    for k in ("npwp",):
        assert not (fields[k]["searchable"] or fields[k]["sortable"] or fields[k]["groupable"])
    branch = {f["key"]: f for f in build_meta("org.branch", frozenset())["fields"]}
    assert branch["company_id"]["type"] == "reference"
    assert branch["company_id"]["ref"] == {"model": "org.company", "labelField": "legal_name"}
    assert branch["company_id"]["immutable"] is True and branch["company_id"]["groupable"]


def test_defaults_and_nullable_follow_schema_and_column() -> None:
    company = {f["key"]: f for f in build_meta("org.company", FULL)["fields"]}
    assert company["functional_currency"]["defaultValue"] == "IDR"
    assert company["fiscal_year_start_month"]["defaultValue"] == 1
    assert "defaultValue" not in company["code"] and "defaultValue" not in company["address"]
    assert company["npwp"]["nullable"] is True and "nullable" not in company["address"]
    branch = {f["key"]: f for f in build_meta("org.branch", FULL)["fields"]}
    assert branch["timezone"]["nullable"] is True and "nullable" not in branch["code"]
    assert "nullable" not in branch["created_at"]


def test_unknown_key_raises() -> None:
    with pytest.raises(KeyError):
        build_meta("org.nope", FULL)


_FIELD_KEYS = {
    "key", "labelKey", "type", "required", "readOnly", "listDefault", "searchable", "sortable",
    "filterable", "groupable", "exportable", "immutable", "filterOps", "maxLength", "options",
    "ref", "widget", "tab", "readPerm", "writePerm", "defaultValue", "nullable",
    "autoNumber", "personal",
}  # fmt: skip


def test_personal_columns_are_marked_for_every_model() -> None:
    """#350: web memakai tanda ini supaya data pribadi tidak masuk draf form di browser."""
    marked = {}
    for key, (_, model) in ui_models().items():
        fields = build_meta(key, FULL)["fields"]
        marked[key] = {f["key"] for f in fields if f.get("personal")}
        personal = getattr(model, "__audit_personal__", frozenset())
        assert marked[key] == personal & {f["key"] for f in fields}
    assert marked["contacts.contact"] == {"email", "phone", "address", "notes"}


@pytest.mark.parametrize("key", sorted(ui_models()))
def test_output_matches_model_meta_contract(key: str) -> None:
    """Bentuk sesuai `ModelMeta`/`FieldMeta` (web/src/records/meta.ts) + tambahan ADR 0019."""
    meta = build_meta(key, FULL)
    assert {"key", "labelKey", "pluralLabelKey", "fields"} <= set(meta)
    for f in meta["fields"]:
        assert set(f) <= _FIELD_KEYS
        assert f["type"] in FIELD_TYPES
        assert isinstance(f["labelKey"], str) and isinstance(f["required"], bool)
        if f["type"] == "reference":
            assert set(f["ref"]) == {"model", "labelField"}
        if f["type"] == "select":
            assert all(set(o) == {"value", "labelKey"} for o in f["options"])
    if workflow := meta.get("workflow"):
        assert workflow["field"] in {f["key"] for f in meta["fields"] if f["readOnly"]}
        for state in workflow["states"]:
            assert {"value", "labelKey", "tone"} <= set(state) <= {
                "value", "labelKey", "tone", "locked",
            }  # fmt: skip
        assert all(a["endpoint"] for a in workflow["actions"])  # tombolnya selalu bisa dijalankan


# ------------------------------------------------------------------ meta-test model terdaftar


def test_registered_models_present() -> None:
    assert {"org.company", "org.branch", "org.warehouse"} <= set(ui_models())


def test_registry_has_no_violations() -> None:
    assert validate_registry(i18n_catalogs=CATALOGS) == []


def test_keys_unique() -> None:
    keys = [ui.key for ui, _ in ui_declarations()]
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize("key", sorted(ui_models()))
def test_each_model_valid(key: str) -> None:
    ui, model = ui_models()[key]
    assert validate_model_ui(model, ui, known_keys=set(ui_models()), i18n_catalogs=CATALOGS) == []


@pytest.mark.parametrize("key", sorted(ui_models()))
def test_redacted_columns_not_queryable(key: str) -> None:
    ui, model = ui_models()[key]
    redact = set(getattr(model, "__audit_redact__", ()))
    assert not redact & {*ui.searchable, *ui.sortable, *ui.groupable}


@pytest.mark.parametrize("key", sorted(ui_models()))
def test_permissions_registered(key: str) -> None:
    ui, _ = ui_models()[key]
    module, entity = ui.key.split(".")
    for action in ("view", "create", "edit", "delete"):
        assert permission_registry.is_registered(f"{module}.{ui.menu or entity}.{action}")


# ------------------------------------------------------------------ test negatif (model palsu)


class _FakeBase(DeclarativeBase):
    pass


class _Read(BaseModel):
    id: UUID
    code: str
    secret_note: str | None = None


class _Write(BaseModel):
    code: str = Field(max_length=10)


class Fake(_FakeBase):
    __tablename__ = "fakes"
    __recycle_module__ = "org"  # module_of(Fake) == "org"
    __audit_redact__: ClassVar[frozenset[str]] = frozenset({"secret_note"})
    __table_args__ = (Index("ix_fakes_tenant_id_code", "tenant_id", "code"),)

    id: Mapped[UUID] = mapped_column(sa.Uuid, primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(sa.Uuid)
    code: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(50))
    secret_note: Mapped[str | None] = mapped_column(String(50))


def _ui(**kw: Any) -> ModelUI:
    base: dict[str, Any] = {
        "key": "org.company",
        "read_schema": _Read,
        "create_schema": _Write,
        "update_schema": _Write,
        "endpoints": Endpoints(base="/x"),
        "title_field": "code",
    }
    return ModelUI(**{**base, **kw})


def _check(ui: ModelUI, catalogs: Any = None) -> list[str]:
    return validate_model_ui(
        Fake,  # type: ignore[arg-type]
        ui,
        known_keys={"org.company"},
        i18n_catalogs=catalogs,
        is_permission=lambda _p: True,
    )


def _has(errs: list[str], needle: str) -> bool:
    return any(needle in e for e in errs)


def test_validator_accepts_clean_declaration() -> None:
    assert _check(_ui(sortable=("code",), searchable=("code",))) == []
    assert _has(_check(_ui(key="inv.item")), "module_of")


def test_validator_flags_field_outside_read() -> None:
    assert _has(_check(_ui(searchable=("name",))), "not in the Read schema")
    assert _has(_check(_ui(list_columns=("tenant_id",))), "not in the Read schema")


def test_validator_flags_sortable_without_tenant_index() -> None:
    # `name` ada di Read palsu? tidak -> pakai Read yang memuatnya
    class ReadName(_Read):
        name: str

    errs = _check(_ui(read_schema=ReadName, sortable=("name",)))
    assert _has(errs, "no index starting with tenant_id")
    assert not _has(_check(_ui(read_schema=ReadName, sortable=("name",), small=True,
                               small_reason="tiny")), "no index")  # fmt: skip
    assert _has(_check(_ui(small=True)), "small_reason")


def test_validator_flags_missing_i18n_keys() -> None:
    catalogs = {"id": set(), "en": {"model.org.company", "model.org.company.plural"}}
    errs = _check(_ui(), catalogs)
    # key model hilang di `id`; field label hilang di keduanya (dilaporkan per bahasa)
    assert _has(errs, "i18n keys missing in 'id'")
    assert _has(errs, "i18n keys missing in 'en'")


def test_validator_flags_redacted_column_searchable() -> None:
    for attr in ("searchable", "sortable", "groupable"):
        errs = _check(_ui(**{attr: ("secret_note",)}))
        assert _has(errs, "redacted/encrypted"), attr


def test_validator_flags_unregistered_ref_and_permission() -> None:
    from app.framework.ui_meta import FieldUI

    errs = _check(_ui(fields={"code": FieldUI(ref="nope.nope", write_perm="x.y.edit")}))
    assert _has(errs, "not a registered model key")
    errs = validate_model_ui(
        Fake,
        _ui(),
        known_keys=set(),
        is_permission=lambda _p: False,  # type: ignore[arg-type]
    )
    assert _has(errs, "is not registered")
