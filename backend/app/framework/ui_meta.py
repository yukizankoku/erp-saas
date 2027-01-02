"""Deklarasi `__ui__` & penurunan metadata model untuk halaman list/form generik (ADR 0019 §1).

Model bisnis mendeklarasikan `__ui__ = ModelUI(...)` (dataclass beku, hanya kunci i18n, tanpa teks).
`build_meta(key, permissions)` menurunkan JSON bentuk `ModelMeta` (`web/src/records/meta.ts`) dari:
skema Pydantic `Read` (field terekspos), kolom SQLAlchemy (tipe/panjang), skema `Create/Update`
(required/maxLength), registry permission (aksi CRUD), dan `__approval__` (workflow).

Deny-by-default: `searchable/sortable/filterable/groupable` opt-in; kolom sistem tak terekspos.
Modul ini murni (tanpa I/O, tanpa rute); otorisasi endpoint meta: issue UI-META-2.
"""

import hashlib
import json
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from app.core.iam.registry import registry as permission_registry
from app.framework.approval import APPROVAL_STATUSES, PENDING, SUBMITTABLE, spec_of
from app.framework.audit.redaction import is_sensitive_name
from app.framework.record import SYSTEM_COLUMNS, BaseRecord
from app.framework.recycle import module_of, record_models

META_VERSION = 1

# Tidak pernah terekspos (tabel DB internal); `id`/`version` dibawa `idKey` / header konkurensi.
HIDDEN_COLUMNS: frozenset[str] = SYSTEM_COLUMNS - {"created_at", "updated_at", "created_by"} | {
    "custom_fields",
    "id",
}
FIELD_TYPES = ("text", "number", "money", "date", "datetime", "select", "boolean", "reference")
_SEGMENT = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_CHECK_IN = re.compile(r"^\(?\s*\(?(\w+)\)?\s+IN\s*\((.+)\)\s*\)?$", re.IGNORECASE | re.DOTALL)
_TONES = {
    "draft": "neutral",
    "pending": "warning",
    "approved": "success",
    "rejected": "danger",
    "returned": "info",
}

_OPS: dict[str, tuple[str, ...]] = {
    "text": ("eq", "ne", "in", "contains", "isnull"),
    "number": ("eq", "ne", "in", "gt", "gte", "lt", "lte", "between", "isnull"),
    "date": ("eq", "ne", "gt", "gte", "lt", "lte", "between", "isnull"),
    "select": ("eq", "ne", "in", "isnull"),
    "reference": ("eq", "ne", "in", "isnull"),
    "boolean": ("eq",),
}
_OPS["money"] = _OPS["number"]
_OPS["datetime"] = _OPS["date"]
_GROUPABLE_TYPES = frozenset({"select", "boolean", "reference"})


# ------------------------------------------------------------------ deklarasi (dataclass beku)


@dataclass(frozen=True, slots=True)
class FieldUI:
    """Penyesuaian per field (semua opsional). `ref` = key model target (type menjadi reference)."""

    ref: str | None = None
    ref_label_field: str | None = None  # default: `title_field` model target
    widget: str | None = None
    tab: str | None = None  # kunci i18n tab
    read_perm: str | None = None
    write_perm: str | None = None
    hidden: bool = False  # ada di Read tetapi tidak dipakai UI (mis. kunci storage)
    type: str | None = None  # override tipe turunan (mis. "money")


@dataclass(frozen=True, slots=True)
class StateUI:
    value: str
    label_key: str
    tone: str = "neutral"
    locked: bool = False  # isi record tidak bisa diubah selama berstatus ini


@dataclass(frozen=True, slots=True)
class ActionUI:
    key: str
    perm: str
    from_: tuple[str, ...]
    to: str
    label_key: str | None = None  # default `action.<model key>.<key>`
    risky: bool = False
    endpoint: str | None = None  # sufiks path di bawah `endpoints.base`/{id}


@dataclass(frozen=True, slots=True)
class WorkflowUI:
    field: str
    states: tuple[StateUI, ...]
    actions: tuple[ActionUI, ...] = ()


@dataclass(frozen=True, slots=True)
class Endpoints:
    base: str


MAX_LINES = 500  # batas atas dan bawaan jumlah baris satu dokumen (ADR 0024)


@dataclass(frozen=True, slots=True)
class LinesUI:
    """Baris dokumen (kunci `lines`). `table` = tabel model barisnya, anak `__recycle_children__`
    dokumennya dengan kolom `position`. `min` diperiksa saat diajukan, bukan saat disimpan."""

    table: str
    input_schema: type[BaseModel]  # `id` (opsional) + kolom yang boleh diisi klien
    read_schema: type[BaseModel]
    fields: Mapping[str, FieldUI] = field(default_factory=dict)
    min: int = 0
    max: int = MAX_LINES
    totals: tuple[str, ...] = ()
    balanced: bool = False
    # Kolom yang hanya diisi `prepare_lines`: dikosongkan sebelum kait, wajib terisi sesudahnya.
    computed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelUI:
    key: str
    read_schema: type[BaseModel]
    create_schema: type[BaseModel]
    update_schema: type[BaseModel]
    endpoints: Endpoints
    title_field: str
    list_columns: tuple[str, ...] = ()
    searchable: tuple[str, ...] = ()
    sortable: tuple[str, ...] = ()
    filterable: tuple[str, ...] = ()
    groupable: tuple[str, ...] = ()  # tambahan eksplisit utk text; select/boolean/ref otomatis
    fields: Mapping[str, FieldUI] = field(default_factory=dict)
    workflow: WorkflowUI | None = None
    menu: str | None = None  # menu permission; default = entitas pada key
    small: bool = False  # tabel kecil per tenant: sort/filter tanpa indeks diizinkan
    small_reason: str = ""
    lines: LinesUI | None = None
    computed: tuple[str, ...] = ()  # kolom kepala seperti `LinesUI.computed`; hanya dengan `lines`


def lines_of(model: type) -> LinesUI | None:
    lines: LinesUI | None = getattr(getattr(model, "__ui__", None), "lines", None)
    return lines


# ------------------------------------------------------------------ registry


def ui_declarations() -> list[tuple[ModelUI, type[BaseRecord]]]:
    """Semua (`__ui__`, model) model `BaseRecord` terpetakan, urut key (duplikat tetap muncul)."""
    found = [
        (ui, model)
        for model in record_models().values()
        if isinstance(ui := vars(model).get("__ui__"), ModelUI)
    ]
    return sorted(found, key=lambda pair: pair[0].key)


def ui_models() -> dict[str, tuple[ModelUI, type[BaseRecord]]]:
    return {ui.key: (ui, model) for ui, model in ui_declarations()}


def _split_key(key: str) -> tuple[str, str]:
    module, _, entity = key.partition(".")
    return module, entity


def _menu_of(ui: ModelUI) -> str:
    return ui.menu or _split_key(ui.key)[1]


def permission_code(ui: ModelUI, action: str) -> str:
    return f"{_split_key(ui.key)[0]}.{_menu_of(ui)}.{action}"


# ------------------------------------------------------------------ introspeksi kolom


def _table(model: type) -> sa.Table:
    table: sa.Table = sa.inspect(model).local_table
    return table


def _column(model: type, name: str) -> sa.Column[Any] | None:
    mapper: Any = sa.inspect(model)
    prop = mapper.attrs.get(name)
    cols = getattr(prop, "columns", None)
    return cols[0] if cols else None


def _is_approval_status(model: type, name: str) -> bool:
    spec = spec_of(model)
    return spec is not None and spec.status_column == name


def _check_options(model: type, column: sa.Column[Any]) -> list[str] | None:
    if isinstance(column.type, sa.Enum):
        return list(column.type.enums)
    if _is_approval_status(model, column.name):
        return list(APPROVAL_STATUSES)
    table = _table(model)
    for con in table.constraints:
        if not isinstance(con, sa.CheckConstraint):
            continue
        m = _CHECK_IN.match(str(con.sqltext).strip())
        if m and m.group(1) == column.name:
            return re.findall(r"'([^']*)'", m.group(2)) or None
    return None


def _in_tenant_fk(model: type, column: sa.Column[Any]) -> bool:
    table = _table(model)
    for con in table.foreign_key_constraints:
        names = [c.name for c in con.columns]
        if column.name in names and "tenant_id" in names and column.name != "tenant_id":
            return True
    return False


def derive_type(model: type, name: str, fui: FieldUI | None) -> str | None:
    """Tipe field UI dari kolom SQLAlchemy; `None` = tak terpetakan (field tidak dieksposkan)."""
    if fui is not None and fui.type is not None:
        return fui.type
    if fui is not None and fui.ref is not None:
        return "reference"
    col = _column(model, name)
    if col is None:
        return None
    if _in_tenant_fk(model, col):
        return "reference"
    typ = col.type
    if isinstance(typ, sa.Boolean):
        return "boolean"
    if isinstance(typ, sa.DateTime):
        return "datetime"
    if isinstance(typ, sa.Date):
        return "date"
    if isinstance(typ, sa.Numeric | sa.Integer):
        return "number"
    if isinstance(typ, sa.String | sa.Text | sa.Uuid):
        if isinstance(typ, sa.String) and _check_options(model, col):
            return "select"
        return "text"
    if isinstance(typ, sa.Enum):
        return "select"
    return None  # JSON, LargeBinary (terenkripsi/hash), dll.


def is_redacted(model: type, name: str) -> bool:
    """Kolom redaksi audit/terenkripsi/bernama sensitif: tak boleh searchable/sortable/groupable."""
    if name in getattr(model, "__audit_redact__", frozenset()) or is_sensitive_name(name):
        return True
    col = _column(model, name)
    return col is not None and isinstance(col.type, sa.LargeBinary)


def _pyd_field(schema: type[BaseModel], name: str) -> FieldInfo | None:
    return schema.model_fields.get(name)


def _max_length(ui: ModelUI, model: type, name: str) -> int | None:
    for schema in (ui.create_schema, ui.update_schema):
        info = _pyd_field(schema, name)
        if info is None:
            continue
        for meta in info.metadata:
            value = getattr(meta, "max_length", None)
            if isinstance(value, int):
                return value
    col = _column(model, name)
    length = getattr(getattr(col, "type", None), "length", None)
    return length if isinstance(length, int) else None


def exposed_fields(ui: ModelUI, model: type) -> list[str]:
    """Field `Read` yang dieksposkan: bukan kolom sistem/disembunyikan, tipenya terpetakan."""
    out: list[str] = []
    for name in ui.read_schema.model_fields:
        fui = ui.fields.get(name)
        if name in HIDDEN_COLUMNS or (fui is not None and fui.hidden):
            continue
        if derive_type(model, name, fui) is not None:
            out.append(name)
    return out


# ------------------------------------------------------------------ build_meta


def _ref_meta(ui: ModelUI, name: str, fui: FieldUI | None) -> dict[str, str] | None:
    target = fui.ref if fui else None
    if target is None:
        return None
    label = fui.ref_label_field if fui and fui.ref_label_field else None
    if label is None:
        pair = ui_models().get(target)
        label = pair[0].title_field if pair else "id"
    return {"model": target, "labelField": label}


def is_groupable(ui: ModelUI, name: str, typ: str) -> bool:
    """Aturan `groupable` tunggal untuk metadata dan whitelist query (ADR 0019 §6)."""
    return name in ui.groupable or (name in ui.filterable and typ in _GROUPABLE_TYPES)


def filter_ops(typ: str) -> tuple[str, ...]:
    return _OPS.get(typ, ("eq",))


def _field_meta(
    ui: ModelUI, model: type, name: str, perms: frozenset[str]
) -> dict[str, Any] | None:
    fui = ui.fields.get(name)
    if fui is not None and fui.read_perm and fui.read_perm not in perms:
        return None
    typ = derive_type(model, name, fui)
    assert typ is not None
    create_f, update_f = _pyd_field(ui.create_schema, name), _pyd_field(ui.update_schema, name)
    read_only = (create_f is None and update_f is None) or bool(
        fui and fui.write_perm and fui.write_perm not in perms
    )
    searchable = name in ui.searchable
    sortable = name in ui.sortable
    filterable = name in ui.filterable
    out: dict[str, Any] = {
        "key": name,
        "labelKey": f"field.{ui.key}.{name}",
        "type": typ,
        "required": bool(create_f is not None and create_f.is_required()),
        "readOnly": read_only,
        "listDefault": name in ui.list_columns,
        "searchable": searchable,
        "sortable": sortable,
        "filterable": filterable,
        "groupable": is_groupable(ui, name, typ),
    }
    if create_f is not None and update_f is None:
        out["immutable"] = True  # boleh diisi saat create, tak bisa diubah (mis. company_id)
    if name == "code" and getattr(model, "__numbered__", False):
        out["autoNumber"] = True  # kosong saat create = nomor dari seri penomoran
    if is_redacted(model, name):
        out["exportable"] = False  # tampil di layar, tetapi tidak masuk berkas ekspor
    if name in getattr(model, "__audit_personal__", frozenset()):
        out["personal"] = True  # data pribadi: web tidak menyimpannya di draf form
    default = None if create_f is None or create_f.is_required() else create_f.default
    if isinstance(default, str | int) and default != "":
        out["defaultValue"] = default  # mengisi form record baru, sama dengan default server
    col = _column(model, name)
    if update_f is not None and col is not None and col.nullable:
        out["nullable"] = True  # dikosongkan = `null`, bukan teks kosong
    if filterable:
        out["filterOps"] = list(filter_ops(typ))
    if (length := _max_length(ui, model, name)) is not None and typ == "text":
        out["maxLength"] = length
    if typ == "select":
        values = _check_options(model, col) if col is not None else None
        prefix = f"enum.{ui.key}.{name}"
        if _is_approval_status(model, name):
            prefix = "approvals.status"
        out["options"] = [{"value": v, "labelKey": f"{prefix}.{v}"} for v in (values or [])]
    if (ref := _ref_meta(ui, name, fui)) is not None:
        out["ref"] = ref
    if fui is not None:
        if fui.widget:
            out["widget"] = fui.widget
        if fui.tab:
            out["tab"] = fui.tab
        if fui.read_perm:
            out["readPerm"] = fui.read_perm
        if fui.write_perm:
            out["writePerm"] = fui.write_perm
    return out


def _workflow_from_approval(ui: ModelUI, model: type) -> WorkflowUI | None:
    spec = spec_of(model)
    if spec is None:
        return None
    # Keputusan (setujui/tolak/kembalikan) milik kotak masuk persetujuan, bukan halaman record.
    submit = ActionUI(
        "submit",
        permission_code(ui, "edit"),
        SUBMITTABLE,
        PENDING,
        label_key="approvals.btn.submit",
        endpoint="submit",
    )
    return WorkflowUI(
        field=spec.status_column,
        states=tuple(
            StateUI(s, f"approvals.status.{s}", _TONES[s], locked=s == PENDING)
            for s in APPROVAL_STATUSES
        ),
        actions=(submit,),
    )


def _workflow_meta(ui: ModelUI, model: type, perms: frozenset[str]) -> dict[str, Any] | None:
    wf = ui.workflow or _workflow_from_approval(ui, model)
    if wf is None:
        return None
    actions = []
    for a in wf.actions:
        if a.perm not in perms:  # tanpa izin: dihapus, bukan disabled
            continue
        item: dict[str, Any] = {
            "key": a.key,
            "labelKey": a.label_key or f"action.{ui.key}.{a.key}",
            "perm": a.perm,
            "from": list(a.from_),
            "to": a.to,
            "risky": a.risky,
        }
        if a.endpoint:
            item["endpoint"] = a.endpoint
        actions.append(item)
    return {
        "field": wf.field,
        "states": [
            {"value": s.value, "labelKey": s.label_key, "tone": s.tone}
            | ({"locked": True} if s.locked else {})
            for s in wf.states
        ],
        "actions": actions,
    }


def build_meta(key: str, permissions: frozenset[str]) -> dict[str, Any]:
    """`ModelMeta` untuk `key` bagi pemegang `permissions`; `KeyError` bila key tak dikenal."""
    ui, model = ui_models()[key]
    return _build(ui, model, permissions)


def _lines_meta(ui: ModelUI, permissions: frozenset[str]) -> dict[str, Any] | None:
    """`ModelMeta.lines` (ADR 0024 §4): field baris berbentuk sama dengan field kepala."""
    spec = ui.lines
    if spec is None:
        return None
    model = record_models()[spec.table]
    line = ModelUI(
        key=f"{ui.key}.lines",  # kunci i18n `field.<key>.lines.<nama>`
        read_schema=spec.read_schema,
        create_schema=spec.input_schema,
        update_schema=spec.input_schema,
        endpoints=ui.endpoints,
        title_field="id",
        fields=spec.fields,
    )
    return {
        "labelKey": f"field.{ui.key}.lines",
        "fields": [
            meta
            for name in exposed_fields(line, model)
            if name not in ("id", "position")
            and (meta := _field_meta(line, model, name, permissions)) is not None
        ],
        "min": spec.min,
        "max": spec.max,
        "totals": list(spec.totals),
        "balanced": spec.balanced,
    }


def _build(ui: ModelUI, model: type, permissions: frozenset[str]) -> dict[str, Any]:
    fields = [
        f
        for name in exposed_fields(ui, model)
        if (f := _field_meta(ui, model, name, permissions)) is not None
    ]
    actions = {a: permission_code(ui, a) in permissions for a in ("create", "edit", "delete")}
    actions |= {a: permission_code(ui, a) in permissions for a in ("export", "import", "print")}
    out: dict[str, Any] = {
        "meta_version": META_VERSION,
        "key": ui.key,
        "labelKey": f"model.{ui.key}",
        "pluralLabelKey": f"model.{ui.key}.plural",
        "idKey": "id",
        "titleField": ui.title_field,
        "fields": fields,
        "actions": actions,
        "endpoints": {"base": ui.endpoints.base},
    }
    if (wf := _workflow_meta(ui, model, permissions)) is not None:
        out["workflow"] = wf
    if (lines := _lines_meta(ui, permissions)) is not None:
        out["lines"] = lines
    # Panel samping (ADR 0019 §4): hanya petunjuk UI, endpoint panel tetap memeriksa izin sendiri.
    if "core.audit.view" in permissions and not getattr(model, "__audit_disabled__", False):
        out["panels"] = [{"key": "audit"}]
        # = `audit_log.entity_type` (nama tabel, lihat `framework.audit.recorder`).
        out["endpoints"]["audit_entity_type"] = model.__tablename__  # type: ignore[attr-defined]
    if "core.approval.view" in permissions and spec_of(model) is not None:
        out.setdefault("panels", []).append({"key": "approval"})
    if "core.attachments.view" in permissions and hasattr(model, "__attachment_parent__"):
        may = {
            name: {f"core.attachments.{action}", permission_code(ui, "edit")} <= permissions
            for name, action in (("upload", "create"), ("delete", "delete"))
        }
        out.setdefault("panels", []).append({"key": "attachments"} | may)
    return out


def meta_fingerprint(key: str) -> str:
    """Hash registry untuk `key` (metadata dengan semua izin): berubah bila deklarasi berubah."""
    ui, model = ui_models()[key]
    blob = json.dumps(_build(ui, model, _all_perms(ui)), sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


# ------------------------------------------------------------------ kunci i18n & validasi


def i18n_keys(ui: ModelUI, model: type) -> set[str]:
    """Semua kunci i18n yang dihasilkan `build_meta` (semua izin) — untuk meta-test katalog."""
    meta = _build(ui, model, _all_perms(ui))
    keys = {meta["labelKey"], meta["pluralLabelKey"]}
    lines = meta.get("lines", {"fields": []})
    if "labelKey" in lines:
        keys.add(lines["labelKey"])
    for f in (*meta["fields"], *lines["fields"]):
        keys.add(f["labelKey"])
        keys.update(o["labelKey"] for o in f.get("options", ()))
        if f.get("tab"):
            keys.add(f["tab"])
    wf = meta.get("workflow")
    if wf:
        keys.update(s["labelKey"] for s in wf["states"])
        keys.update(a["labelKey"] for a in wf["actions"])
    return keys


def _all_perms(ui: ModelUI) -> frozenset[str]:
    perms = {permission_code(ui, a) for a in ("view", "create", "edit", "delete", "export")}
    if ui.workflow:
        perms |= {a.perm for a in ui.workflow.actions}
    perms |= {"core.approval.view", "core.audit.view"}
    perms |= {f"core.attachments.{action}" for action in ("view", "create", "delete")}
    perms |= {p for f in ui.fields.values() for p in (f.read_perm, f.write_perm) if p}
    return frozenset(perms)


def _has_tenant_index(model: type, name: str) -> bool:
    col = _column(model, name)
    if col is None:
        return False
    table = _table(model)
    candidates: list[list[str]] = [[c.name for c in ix.columns] for ix in table.indexes]
    candidates += [
        [c.name for c in con.columns]
        for con in table.constraints
        if isinstance(con, sa.UniqueConstraint | sa.PrimaryKeyConstraint)
    ]
    return any(cols[:1] == ["tenant_id"] and col.name in cols[1:] for cols in candidates)


def validate_model_ui(
    model: type,
    ui: ModelUI,
    *,
    known_keys: Collection[str],
    i18n_catalogs: Mapping[str, Collection[str]] | None = None,
    is_permission: Callable[[str], bool] = permission_registry.is_registered,
) -> list[str]:
    """Daftar pelanggaran aturan meta-test ADR 0019 §1 untuk satu model (kosong = valid)."""
    errs: list[str] = []
    k = ui.key
    parts = k.split(".")
    if len(parts) != 2 or not all(_SEGMENT.fullmatch(p) for p in parts):
        errs.append(f"{k}: key must be <module>.<entity>")
    elif module_of(model) != parts[0]:
        errs.append(f"{k}: module_of(model)={module_of(model)!r} does not match key module")
    read = set(ui.read_schema.model_fields)
    named: dict[str, tuple[str, ...]] = {
        "list_columns": ui.list_columns,
        "searchable": ui.searchable,
        "sortable": ui.sortable,
        "filterable": ui.filterable,
        "groupable": ui.groupable,
        "fields": tuple(ui.fields),
        "title_field": (ui.title_field,),
    }
    for attr, names in named.items():
        for n in names:
            if n not in read:
                errs.append(f"{k}: {attr} references {n!r} which is not in the Read schema")
            elif n in HIDDEN_COLUMNS:
                errs.append(f"{k}: {attr} references system column {n!r}")
            elif ui.fields.get(n) is not None and ui.fields[n].hidden and attr != "fields":
                errs.append(f"{k}: {attr} references hidden field {n!r}")
            elif attr != "fields" and derive_type(model, n, ui.fields.get(n)) is None:
                errs.append(f"{k}: {attr} references {n!r} which has no exposable type")
    for n in (*ui.searchable, *ui.sortable, *ui.groupable):
        if n in read and is_redacted(model, n):
            errs.append(
                f"{k}: redacted/encrypted column {n!r} must not be searchable/sortable/groupable"
            )
    if ui.small and not ui.small_reason:
        errs.append(f"{k}: small=True requires small_reason")
    if not ui.small:
        for n in dict.fromkeys((*ui.sortable, *ui.filterable)):
            if n in read and not _has_tenant_index(model, n):
                errs.append(
                    f"{k}: {n!r} is sortable/filterable but has no index starting with tenant_id"
                )
    for n, fui in ui.fields.items():
        if fui.ref is not None and fui.ref not in known_keys:
            errs.append(f"{k}: field {n!r} ref {fui.ref!r} is not a registered model key")
        for p in (fui.read_perm, fui.write_perm):
            if p and not is_permission(p):
                errs.append(f"{k}: field {n!r} permission {p!r} is not registered")
    for a in ("view", "create", "edit", "delete"):
        if not is_permission(permission_code(ui, a)):
            errs.append(f"{k}: permission {permission_code(ui, a)!r} is not registered")
    wf = ui.workflow or _workflow_from_approval(ui, model)
    if wf is not None:
        for a_ui in wf.actions:
            if not is_permission(a_ui.perm):
                errs.append(f"{k}: action {a_ui.key!r} permission {a_ui.perm!r} is not registered")
    if i18n_catalogs is not None and not errs:
        needed = i18n_keys(ui, model)
        for lang, catalog in i18n_catalogs.items():
            missing = sorted(needed - set(catalog))
            if missing:
                errs.append(f"{k}: i18n keys missing in {lang!r}: {', '.join(missing)}")
    return errs


def validate_registry(
    *,
    i18n_catalogs: Mapping[str, Collection[str]] | None = None,
    is_permission: Callable[[str], bool] = permission_registry.is_registered,
) -> list[str]:
    decls = ui_declarations()
    keys = [ui.key for ui, _ in decls]
    errs = [f"duplicate model ui key: {k}" for k in sorted({k for k in keys if keys.count(k) > 1})]
    for ui, model in decls:
        errs += validate_model_ui(
            model,
            ui,
            known_keys=set(keys),
            i18n_catalogs=i18n_catalogs,
            is_permission=is_permission,
        )
    return errs
