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
    "contacts.payment_term": Target(
        table="contacts_payment_terms", in_company=False, module="contacts"
    ),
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


DEMO = yaml.safe_load((ROOT / "scripts/module_specs/demo.yaml").read_text("utf-8"))
DEMO_TARGETS = TARGETS | {
    "demo.tag": Target(table="demo_tags", in_company=False, module="demo"),
    "products.product": Target(table="products", in_company=False, module="products"),
    "org.warehouse": Target(
        table="warehouses",
        in_company=True,
        module="org",
        limited_by=frozenset({"branch", "warehouse"}),
    ),
}
LINE_TEXT = {
    "name": "memo",
    "type": "text",
    "max": 5000,
    "personal": False,
    "label": {"id": "Memo", "en": "Memo"},
}


def _demo(
    order: dict[str, Any] | None = None,
    lines: dict[str, Any] | None = None,
    total: dict[str, Any] | None = None,
    line: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`demo.yaml` dengan perubahan pada pesanan, `lines`, field `total`, atau field baris."""
    data: dict[str, Any] = copy.deepcopy(DEMO)
    resource = data["resources"][1]
    block = resource["lines"]
    resource |= order or {}
    next(f for f in resource["fields"] if f["name"] == "total").update(total or {})
    block["fields"][1] |= line or {}
    block["fields"] += [extra] if extra else []
    block |= lines or {}
    return data


def _line(name: str, kind: str, **more: Any) -> dict[str, Any]:
    return {"name": name, "type": kind, "label": {"id": "X", "en": "X"}} | more


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_demo({"approval": None}), "`lines` needs `approval`"),
        (_demo({"parent": "tag"}), "cannot be combined with `parent`"),
        (_demo({"lines": None, "approval": None}), "title `code` is only allowed with `lines`"),
        (_demo(total={"computed": False}), "approval amount must be `computed`"),
        (_demo(extra=_line("memo", "long_text", personal=False)), "no `long_text` or `unique`"),
        (_demo(extra=_line("memo", "text", unique=True, personal=False)), "no `long_text`"),
        (_demo(extra=LINE_TEXT), "exceeds 500000"),
        (_demo(extra=_line("position", "integer")), "'position' is reserved"),
        (_demo(extra=_line("order_id", "ref", ref="demo.tag")), "order_id is reserved"),
        (_demo(extra=_line("lines", "integer")), "reserved"),
        (_demo(extra=_line("quantity", "integer")), "duplicate field names"),
        (_demo(line={"computed": True}), "excludes `required`"),
        (_demo(extra=_line("memo", "date", computed=True)), "only for numbers"),
        (_demo(extra=_line("tax", "money", computed=True, min=0)), "excludes `required`"),
        (_demo(extra=_line("tax", "money", computed=True, example="1")), "no `example`"),
        (_demo(lines={"totals": ["note"]}), "`totals`"),
        (_demo(lines={"totals": ["amount", "amount"]}), "`totals`"),
        (_demo(lines={"min": 201}), "`min` is larger than `max`"),
        (_demo(lines={"max": 501}), "less than or equal to 500"),
        (_demo(lines={"fields": [_line("tax", "money", computed=True)]}), "written by clients"),
        (_spec(name="lines"), "reserved"),
    ],
)
def test_bad_line_specifications_are_refused(data: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ModuleSpec.model_validate(data)


@pytest.mark.parametrize("approval", [None, {"amount": "fee"}])
def test_computed_needs_lines(approval: dict[str, str] | None) -> None:
    """Tanpa `lines` tidak ada kait yang mengisinya, termasuk untuk nominal persetujuan."""
    data: dict[str, Any] = copy.deepcopy(DEMO)
    tag = data["resources"][0]
    tag["fields"].append(_line("fee", "money", computed=True))
    if approval:
        tag |= {"scope": "company", "approval": approval}
    with pytest.raises(ValidationError, match="`computed` needs `lines`"):
        ModuleSpec.model_validate(data)


def test_names_taken_by_the_lines_are_refused() -> None:
    data = _demo()
    data["resources"].append(copy.deepcopy(data["resources"][0]) | {"name": "order_line"})
    data["resources"][-1]["plural"] = "order_notes"
    with pytest.raises(ValidationError, match="is taken by its lines"):
        ModuleSpec.model_validate(data)


def test_a_line_cannot_refer_to_data_of_a_dimension_the_document_lacks() -> None:
    data = _demo(extra=_line("warehouse_id", "ref", ref="org.warehouse"))
    spec = ModuleSpec.model_validate(data)
    new_module.check_targets(spec, DEMO_TARGETS)  # kepala punya cabang
    order = data["resources"][1]
    order["fields"] = [f for f in order["fields"] if f["name"] not in ("branch_id", "contact_id")]
    with pytest.raises(SystemExit, match=r"lines.warehouse_id: 'org.warehouse' is limited by"):
        new_module.check_targets(ModuleSpec.model_validate(data), DEMO_TARGETS)


def test_lines_generate_a_guarded_model_without_their_own_routes() -> None:
    files = generated_files(ModuleSpec.model_validate(DEMO), DEMO_TARGETS)
    models, schemas, controllers, permissions = (
        " ".join(files[f"modules/demo/generated/{name}.py"].split())
        for name in ("models", "schemas", "controllers", "permissions")
    )
    assert "class OrderLine(BaseRecord, Base):" in models
    assert '__tablename__ = "demo_order_lines"' in models
    assert "__recycle_children__ = ('demo_order_lines', )" in models
    assert '"ix_demo_order_lines_order_id", "tenant_id", "order_id", "position"' in models
    assert "lines=LinesUI(table='demo_order_lines'" in models
    assert "class OrderLineIn(CleanInput): id: UUID | None = None" in schemas
    assert "class OrderDetail(OrderRead):" in schemas
    # `computed`: dibaca, tidak pernah ditulis klien, bermula 0.
    assert schemas.count("total: DecimalStr") == 1 and "total: DecimalIn" not in schemas
    assert 'total: Mapped[Decimal] = mapped_column(Numeric(20, 4), server_default=text("0"))' in (
        models
    )
    # Batas digit juga di baris, supaya angka terlalu besar menjadi 422.
    assert "price: DecimalIn = Field(ge=0, max_digits=20, decimal_places=4)" in schemas
    assert '"/orders/import"' not in controllers and '"/tags/import"' in controllers
    assert "order_lines" not in controllers and "order_lines" not in permissions
    assert "_LINE_ACTIONS = ('view', 'create', 'edit', 'delete', 'restore', 'export'" in permissions
    keys = new_module.i18n_keys(ModuleSpec.model_validate(DEMO))
    assert {"field.demo.order.lines.amount", "audit.entity.demo_order_lines"} <= set(keys)


def test_computed_columns_are_declared_and_the_service_stub_asks_for_them() -> None:
    spec = ModuleSpec.model_validate(DEMO)
    models = " ".join(
        generated_files(spec, DEMO_TARGETS)["modules/demo/generated/models.py"].split()
    )
    assert "computed=('amount', )" in models and "computed=('total', )" in models
    stub = new_module.render_service(spec, spec.resources[1])
    ast.parse(stub)
    assert "async def prepare_lines(" in stub and "isi total, lines.amount" in stub
    assert "NotImplementedError" in stub
    assert "prepare_lines" not in new_module.render_service(spec, spec.resources[0])


def test_the_line_limit_matches_the_framework() -> None:
    from app.framework.ui_meta import MAX_LINES

    assert new_module.MAX_LINES == MAX_LINES


def test_limits_reach_the_input_schema_and_the_table() -> None:
    files = generated_files(ModuleSpec.model_validate(DEMO), DEMO_TARGETS)
    schemas, models = (
        files["modules/demo/generated/schemas.py"],
        files["modules/demo/generated/models.py"],
    )
    assert "ge=0, max_digits=20, decimal_places=4" in schemas
    assert "gt=0, max_digits=20, decimal_places=10" in schemas
    # Teks unik yang kosong akan dianggap kembar, jadi teks kosong ditolak di input.
    assert "reference: str | None = Field(default=None, min_length=1, max_length=40)" in schemas
    assert 'CheckConstraint("deposit >= 0", name="deposit")' in models
    assert 'CheckConstraint("rate > 0", name="rate")' in models
    assert '"reference", unique=True, postgresql_where=NOT_DELETED' in models
    assert "searchable=('code', 'reference')" in models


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
    address = {"name": "site", "plural": "sites", "label": label, "fields": fields}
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


def _with_child(**change: Any) -> dict[str, Any]:
    data: dict[str, Any] = copy.deepcopy(EXAMPLE)
    address = next(r for r in data["resources"] if r["name"] == "address")
    address.update(change)
    return data


def test_a_child_resource_follows_its_parent() -> None:
    spec = ModuleSpec.model_validate(EXAMPLE)
    files = generated_files(spec, TARGETS)
    models = files["modules/contacts/generated/models.py"]
    assert "__inherits__ = ('contact_id', ('branch_id', ))" in models
    assert "__detail_children__ = (" in models
    assert "__recycle_children__" not in models  # bukan baris dokumen
    classes = {
        node.name: {
            n.target.id for n in node.body
            if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
        }
        for node in ast.parse(files["modules/contacts/generated/schemas.py"]).body
        if isinstance(node, ast.ClassDef)
    }  # fmt: skip
    assert "branch_id" not in classes["AddressCreate"] | classes["AddressUpdate"]
    assert "contact_id" in classes["AddressCreate"] - classes["AddressUpdate"]
    assert "branch_id" in classes["AddressRead"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"parent": "nothing"}, "another resource"),
        ({"parent": "address"}, "another resource"),
        ({"parent": "payment_term"}, "scope company"),
        ({"parent": "category"}, "scope company"),
        ({"scope": "tenant"}, "scope company"),
    ],
)
def test_a_bad_parent_is_refused(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ModuleSpec.model_validate(_with_child(**change))


def test_a_child_needs_one_required_link_and_no_branch_of_its_own() -> None:
    data = _with_child()
    fields = next(r for r in data["resources"] if r["name"] == "address")["fields"]
    link = next(f for f in fields if f["name"] == "contact_id")
    link["required"] = False
    with pytest.raises(ValidationError, match="required field"):
        ModuleSpec.model_validate(data)
    link["required"] = True
    fields.append(
        {"name": "branch_id", "type": "ref", "ref": "org.branch", "label": {"id": "C", "en": "B"}}
    )
    with pytest.raises(ValidationError, match="come from `parent`"):
        ModuleSpec.model_validate(data)


def _with_unique(*group: str) -> dict[str, Any]:
    data: dict[str, Any] = copy.deepcopy(EXAMPLE)
    address = next(r for r in data["resources"] if r["name"] == "address")
    address["unique_together"] = [list(group)]
    return data


def test_unique_together_becomes_a_partial_index() -> None:
    spec = ModuleSpec.model_validate(_with_unique("contact_id", "kind"))
    models = generated_files(spec, TARGETS)["modules/contacts/generated/models.py"]
    assert "'uq_contacts_addresses_contact_id_kind'" in models.replace('"', "'")


@pytest.mark.parametrize(
    ("group", "message"),
    [
        (("contact_id",), "two or more"),
        (("contact_id", "contact_id"), "two or more"),
        (("contact_id", "nothing"), "two or more"),
        (("contact_id", "name"), "personal field"),
        (("contact_id", "is_default"), "must be required"),
    ],
)
def test_a_bad_unique_together_is_refused(group: tuple[str, ...], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ModuleSpec.model_validate(_with_unique(*group))


def test_the_same_unique_together_group_twice_is_refused() -> None:
    data = _with_unique("contact_id", "kind")
    resource = next(r for r in data["resources"] if r.get("unique_together"))
    resource["unique_together"].append(["kind", "contact_id"])
    with pytest.raises(ValidationError, match="duplicate `unique_together`"):
        ModuleSpec.model_validate(data)


def test_personal_fields_are_not_searched_in_the_recycle_bin() -> None:
    """#445: Recycle Bin tidak mencari dengan data pribadi (nama orang kontak, nama alamat)."""
    spec = ModuleSpec.model_validate(EXAMPLE)
    tree = ast.parse(generated_files(spec, TARGETS)["modules/contacts/generated/models.py"])
    personal: dict[str, set[str]] = {
        r.cls: {f.name for f in r.fields if f.personal} for r in spec.resources
    }
    searched: dict[str, tuple[str, ...]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if (
                    isinstance(item, ast.Assign)
                    and isinstance(item.targets[0], ast.Name)
                    and item.targets[0].id == "__recycle_search__"
                ):
                    searched[node.name] = ast.literal_eval(item.value)
    assert searched.keys() == personal.keys()
    assert any(personal.values())  # contoh memang memuat data pribadi
    for cls, columns in searched.items():
        assert "code" in columns
        assert not set(columns) & personal[cls], cls
