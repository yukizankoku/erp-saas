"""Generator modul (ADR 0021): spesifikasi ditolak dengan jelas, teks bebas tidak menjadi kode."""

import ast
import copy
import json
import sys
from pathlib import Path
from typing import Any, get_args

import pytest
import yaml
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import new_module  # noqa: E402
from new_module import ModuleSpec, Target, generated_files  # noqa: E402

EXAMPLE = yaml.safe_load((ROOT / "backend/app/modules/contacts/module.yaml").read_text("utf-8"))
TARGETS = {
    "org.company": Target(table="companies", in_company=False, module="org"),
    "org.branch": Target(table="branches", in_company=True, module="org"),
    "contacts.category": Target(table="contacts_categories", in_company=False, module="contacts"),
    "contacts.contact": Target(table="contacts", in_company=True, module="contacts"),
}


PAGE = {
    "name": "merge_tool",
    "route": "merge_tools",
    "label": {"id": "Gabung", "en": "Merge"},
    "actions": ["view", "edit"],
}


def _spec(change: dict[str, Any] | None = None, **field: Any) -> dict[str, Any]:
    """Contoh dengan perubahan di modul (`change`) atau di field pertama sumber daya kedua."""
    data: dict[str, Any] = copy.deepcopy(EXAMPLE) | (change or {})
    data["resources"][1]["fields"][0] |= field
    return data


def test_the_repository_matches_its_specifications() -> None:
    assert new_module.main(["--check"]) == 0


def test_the_check_only_module_is_not_released() -> None:
    """`module_specs/demo.yaml` hanya untuk check_generator.sh, yang bekerja di salinan repo."""
    assert not (ROOT / "backend/app/modules/demo").exists()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_spec({"module": "Contacts"}), "pattern"),
        (_spec({"module": "a/../b"}), "pattern"),
        (_spec({"module": "class"}), "reserved"),
        (_spec({"unknown": 1}), "Extra inputs"),
        (_spec(name="tenant_id"), "reserved"),
        (_spec(name="import"), "reserved"),
        (_spec(name="x_label"), "reserved"),
        (_spec(name="parent_id"), "end with _id"),
        (_spec(type="float"), "Input should be"),
        (_spec(type="select"), "options"),
        (_spec(type="ref"), "ref"),
        (_spec(ref="org.branch"), "ref"),
        (_spec(required=False), "title"),
        (_spec(label={"id": "a\nb", "en": "x"}), "pattern"),
        (_spec(name="approval_status"), "reserved"),
        (_spec(name="approval_editors"), "reserved"),
        (_spec(personal=None), "state `personal: true`"),
        (_spec(name="birth_date", type="date", personal=None), "state `personal: true`"),
        (_spec(unique=True, personal=True), "personal field cannot be `unique`"),
        (_spec(unique=True, type="long_text"), "only for type text"),
        (_spec(min=0), "only for numbers"),
        (_spec(type="money", required=False, min=0, above=0), "not both"),
        (_spec({"pages": [PAGE | {"actions": ["edit"]}]}), "must include `view`"),
        (_spec({"pages": [PAGE | {"actions": ["view", "manage"]}]}), "Input should be"),
        (_spec({"pages": [PAGE | {"name": "contact"}]}), "must be unique"),
        (_spec({"pages": [PAGE | {"route": "contacts"}]}), "must be unique"),
    ],
)
def test_bad_specifications_are_refused(data: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ModuleSpec.model_validate(data)


def test_limits_reach_the_input_schema_and_the_table() -> None:
    data = yaml.safe_load((ROOT / "scripts/module_specs/demo.yaml").read_text("utf-8"))
    tag = Target(table="demo_tags", in_company=False, module="demo")
    files = generated_files(ModuleSpec.model_validate(data), TARGETS | {"demo.tag": tag})
    schemas, models = (
        files["modules/demo/generated/schemas.py"],
        files["modules/demo/generated/models.py"],
    )
    assert "ge=0, max_digits=20, decimal_places=4" in schemas
    assert "gt=0, max_digits=20, decimal_places=10" in schemas
    # Teks unik yang kosong akan dianggap kembar, jadi teks kosong ditolak di input.
    assert "reference: str | None = Field(default=None, min_length=1, max_length=40)" in schemas
    assert 'CheckConstraint("total >= 0", name="total")' in models
    assert 'CheckConstraint("rate > 0", name="rate")' in models
    assert '"reference", unique=True, postgresql_where=NOT_DELETED' in models
    assert "searchable=('code', 'name', 'reference')" in models


def test_a_hand_written_page_only_gets_its_menu_and_permissions() -> None:
    files = generated_files(ModuleSpec.model_validate(_spec({"pages": [PAGE]})), TARGETS)
    permissions = files["modules/contacts/generated/permissions.py"]
    assert """register_menu("contacts", "merge_tool", actions=('view', 'edit', )""" in permissions
    manifest = files["modules/contacts/generated/manifest.py"]
    assert 'route="/contacts/merge-tools", permission="contacts.merge_tool.view")' in manifest
    without = generated_files(ModuleSpec.model_validate(EXAMPLE), TARGETS)
    assert {n for n, c in files.items() if c != without[n]} == {
        "modules/contacts/generated/permissions.py",
        "modules/contacts/generated/manifest.py",
    }


def test_page_actions_are_those_of_the_permission_registry() -> None:
    source = (ROOT / "backend/app/core/iam/registry.py").read_text("utf-8")
    (actions,) = [
        ast.literal_eval(n.value)
        for n in ast.parse(source).body
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "ACTIONS"
    ]
    assert get_args(new_module.Action) == actions


def test_a_tenant_wide_record_cannot_point_into_one_company() -> None:
    data = copy.deepcopy(EXAMPLE)
    link = {"name": "branch_id", "type": "ref", "label": {"id": "C", "en": "B"}}
    data["resources"][0]["fields"].append(link | {"ref": "org.branch"})
    with pytest.raises(SystemExit, match="tenant-wide"):
        new_module.check_targets(ModuleSpec.model_validate(data), TARGETS)
    data["resources"][0]["fields"][-1]["ref"] = "org.nothing"
    with pytest.raises(SystemExit, match="unknown reference"):
        new_module.check_targets(ModuleSpec.model_validate(data), TARGETS)


def test_a_record_must_carry_the_branch_of_what_it_points_to() -> None:
    """Tanpa `branch_id` sendiri, pengguna satu cabang membaca alamat pelanggan cabang lain."""
    data = copy.deepcopy(EXAMPLE)
    label = {"id": "X", "en": "X"}
    fields = [
        {"name": "name", "type": "text", "required": True, "personal": False, "label": label},
        {"name": "contact_id", "type": "ref", "ref": "contacts.contact", "label": label},
    ]
    address = {"name": "address", "plural": "addresses", "label": label, "fields": fields}
    data["resources"].append(address)
    targets = TARGETS | {
        "contacts.contact": TARGETS["contacts.contact"].model_copy(
            update={"limited_by": frozenset({"branch"})}
        )
    }
    with pytest.raises(SystemExit, match="limited by"):
        new_module.check_targets(ModuleSpec.model_validate(data), targets)
    fields.append({"name": "branch_id", "type": "ref", "ref": "org.branch", "label": label})
    new_module.check_targets(ModuleSpec.model_validate(data), targets)


def test_labels_are_only_ever_string_literals() -> None:
    hostile = "\"\"\"'); __import__('os').system('x') #{0}\\"
    spec = ModuleSpec.model_validate(
        _spec({"label": {"id": hostile, "en": hostile}}, label={"id": hostile, "en": hostile})
    )
    for name, content in generated_files(spec, TARGETS).items():
        tree = ast.parse(content, name)
        called = {
            n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and hasattr(n.func, "id")
        }
        assert "__import__" not in called, name


def test_translations_are_added_but_never_overwritten(tmp_path: Path) -> None:
    for lang in ("id", "en"):
        (tmp_path / f"{lang}.json").write_text(json.dumps({"menu.contacts": "Buku alamat"}))
    keys = new_module.i18n_keys(ModuleSpec.model_validate(EXAMPLE))
    added = new_module.add_i18n(tmp_path, keys)
    assert added == 2 * (len(keys) - 1)
    catalog = json.loads((tmp_path / "en.json").read_text())
    assert catalog["menu.contacts"] == "Buku alamat"
    assert catalog["enum.contacts.contact.kind.supplier"] == "Supplier"
    assert new_module.add_i18n(tmp_path, keys) == 0
