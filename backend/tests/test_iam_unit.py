"""Unit IAM tanpa database: registry, klaim `tid`, DataScope, scope, template (ADR 0008)."""

from datetime import UTC, datetime
from typing import Any, ClassVar
from uuid import UUID

import jwt
import pytest
import sqlalchemy as sa

from app.core.iam.registry import PermissionRegistry, registry
from app.core.ids import uuid7
from app.core.security.tokens import AUDIENCE, AccessTokenCodec, InvalidAccessToken
from app.core.tenancy.context import tenant_context
from app.core.tenancy.scope import DataScope
from app.framework.scope import row_in_scope, scope_criteria
from app.modules import registry as _load  # noqa: F401
from app.modules.generated import GENERATED_MODULES
from app.modules.iam.access import require_permission
from app.modules.iam.templates import TEMPLATES
from app.modules.org.models import Branch, Company, Warehouse

SECRET = "s" * 48


# ------------------------------------------------------------------------------------ registry
def test_registry_registers_menu_codes() -> None:
    reg = PermissionRegistry()
    reg.register_menu("acc", "journal", actions=("view", "approve"), label_key="acc.journal")
    assert reg.codes() == {"acc.journal.view", "acc.journal.approve"}
    assert reg.is_registered("acc.journal.view") and not reg.is_registered("acc.journal.edit")


@pytest.mark.parametrize(
    ("module", "menu", "actions"),
    [
        ("Acc", "journal", ("view",)),  # huruf besar
        ("acc", "jour-nal", ("view",)),  # karakter terlarang
        ("1acc", "journal", ("view",)),  # diawali angka
        ("acc", "journal", ("fly",)),  # aksi tak dikenal
        ("acc", "journal", ()),  # tanpa aksi
        ("a" * 33, "journal", ("view",)),  # terlalu panjang
        ("acc", "journal", ("view", "view")),  # duplikat dalam satu menu
    ],
)
def test_registry_rejects_bad_format(module: str, menu: str, actions: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        PermissionRegistry().register_menu(module, menu, actions=actions, label_key="x")


def test_registry_rejects_duplicate_menu_and_is_atomic() -> None:
    reg = PermissionRegistry()
    reg.register_menu("acc", "journal", actions=("view",), label_key="x")
    with pytest.raises(ValueError):
        reg.register_menu("acc", "journal", actions=("create", "view"), label_key="x")
    assert reg.codes() == {"acc.journal.view"}  # gagal = tidak ada yang terdaftar sebagian


def test_global_registry_has_part_a_permissions() -> None:
    org = {
        f"org.{m}.{a}"
        for m in ("company", "branch", "warehouse")
        for a in (
            "view",
            "create",
            "edit",
            "delete",
            "restore",
            "import",
            "export",
            "configure",
        )
    }
    iam = {
        f"iam.{m}.{a}"
        for m in ("member", "role")
        for a in ("view", "create", "edit", "delete", "configure")
    }
    extra = {
        "core.audit.view",
        "core.attachments.view",
        "core.attachments.create",
        "core.attachments.delete",
        "core.numbering.view",
        "core.numbering.configure",
        "core.modules.view",
        "core.modules.configure",
        "core.fields.view",
        "core.fields.configure",
        "core.recycle.view",
        "core.recycle.restore",
        "core.recycle.purge",
        "core.currency.view",
        "core.currency.configure",
        "core.notifications.view",
        "core.notifications.edit",
        "core.approval.view",
        "core.approval.approve",
        "core.approval.configure",
        "core.plan.view",
    }
    generated = {c for c in registry.codes() if c.split(".")[0] in GENERATED_MODULES}
    assert registry.codes() - generated == org | iam | extra
    assert not any(c.endswith(".purge") for c in generated)


def test_require_permission_unregistered_code_fails_at_declaration() -> None:
    with pytest.raises(ValueError):
        require_permission("org.company.fly")
    with pytest.raises(ValueError):
        require_permission("nope.nope.view")
    require_permission("org.company.export")  # terdaftar → tidak error


def test_registry_expand_patterns() -> None:
    assert registry.expand("org.*.view") == {
        f"org.{m}.view" for m in ("company", "branch", "warehouse")
    }
    assert registry.expand("acc.*.*") == frozenset()
    with pytest.raises(ValueError):
        registry.expand("org.*")


def test_templates_are_ten_and_expand_against_registry() -> None:
    assert [t.key for t in TEMPLATES] == [
        "owner", "admin", "finance", "sales", "purchasing",
        "warehouse", "cashier", "hr", "employee", "driver",
    ]  # fmt: skip
    by_key = {t.key: t for t in TEMPLATES}
    assert by_key["owner"].grants_all and by_key["owner"].expand(registry) == []
    admin = set(by_key["admin"].expand(registry))
    # Admin = semua kecuali aksi purge (hapus permanen Recycle Bin hanya Owner/peran khusus).
    assert admin == {c for c in registry.codes() if not c.endswith(".purge")}
    assert set(by_key["finance"].expand(registry)) == registry.expand("org.*.view")
    reg = PermissionRegistry()
    reg.register_menu("x", "y", actions=("view", "purge"), label_key="x")
    assert by_key["admin"].expand(reg) == ["x.y.view"]  # admin = semua kecuali purge


# ------------------------------------------------------------------------------------ codec
def test_codec_tid_is_optional_and_roundtrips() -> None:
    codec = AccessTokenCodec(SECRET, 900)
    user, session, tenant = uuid7(), uuid7(), uuid7()
    assert codec.decode(codec.issue(user, session)).tenant_id is None  # token lama tetap sah
    assert codec.decode(codec.issue(user, session, tenant_id=tenant)).tenant_id == tenant


@pytest.mark.parametrize("tid", ["not-a-uuid", "", 123, ["x"]])
def test_codec_rejects_non_uuid_tid(tid: Any) -> None:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "sub": str(uuid7()), "sid": str(uuid7()), "typ": "access", "aud": AUDIENCE,
        "iat": now, "exp": now + 60, "tid": tid,
    }  # fmt: skip
    token = jwt.encode(payload, SECRET, algorithm="HS256")
    with pytest.raises(InvalidAccessToken):
        AccessTokenCodec(SECRET, 900).decode(token)


# ------------------------------------------------------------------------------------ scope
def test_datascope_from_rows() -> None:
    c1, c2, b, w = uuid7(), uuid7(), uuid7(), uuid7()
    scope = DataScope.from_rows([(c1, None, None), (c2, b, None), (c2, None, w)])
    assert scope.full_companies == {c1}
    assert scope.visible_companies == {c1, c2}
    assert scope.branch_ids == {b} and scope.warehouse_ids == {w} and not scope.all
    assert scope.can_access_company(c2) and not scope.can_access_company(uuid7())
    assert DataScope(all=True).can_access_company(uuid7())
    assert not DataScope().can_access_company(uuid7())  # deny-by-default


def _sql(model: type, scope: DataScope) -> str:
    return str(sa.select(sa.literal(1)).where(scope_criteria(model, scope)).compile(
        compile_kwargs={"literal_binds": False}
    ))  # fmt: skip


def test_scope_criteria_shapes() -> None:
    assert scope_criteria(Warehouse, DataScope(all=True)).compare(sa.true())
    assert scope_criteria(Warehouse, DataScope()).compare(sa.false())  # tanpa baris = nol baris
    c, b, w = uuid7(), uuid7(), uuid7()
    scope = DataScope.from_rows([(c, b, None), (c, None, w)])
    assert "warehouses.branch_id IN" in _sql(Warehouse, scope)
    assert "warehouses.id IN" in _sql(Warehouse, scope)
    assert "companies.id IN" in _sql(Company, scope)  # master level company: visible_companies
    assert "branches.id IN" in _sql(Branch, scope)


def test_row_in_scope_mirrors_criteria() -> None:
    c, other = uuid7(), uuid7()
    b, w = uuid7(), uuid7()
    scope = DataScope.from_rows([(c, b, None)])

    def row(**v: UUID | None) -> Any:
        return lambda attr: v.get(attr)

    assert row_in_scope(Warehouse, scope, row(company_id=c, branch_id=b, id=uuid7()))
    assert not row_in_scope(Warehouse, scope, row(company_id=c, branch_id=other, id=w))
    assert not row_in_scope(Warehouse, scope, row(company_id=c, branch_id=None, id=w))
    assert row_in_scope(Company, scope, row(id=c))  # company terlihat (level master)
    assert not row_in_scope(Company, scope, row(id=other))
    assert not row_in_scope(Warehouse, DataScope(), row(company_id=c, branch_id=b))
    assert row_in_scope(Warehouse, DataScope(all=True), row(company_id=other))


def test_row_in_scope_requires_every_dimension_covered() -> None:
    c, b1, b2, w1, w2 = uuid7(), uuid7(), uuid7(), uuid7(), uuid7()

    def row(**v: UUID | None) -> Any:
        return lambda attr: v.get(attr)

    # Gudang W1 (id) di cabang b1: user cabang b1 boleh, tapi tidak boleh memindah ke cabang b2.
    b1_user = DataScope.from_rows([(c, b1, None)])
    assert row_in_scope(Warehouse, b1_user, row(company_id=c, branch_id=b1, id=w1))
    assert not row_in_scope(Warehouse, b1_user, row(company_id=c, branch_id=b2, id=w1))
    # User gudang-saja: gudang W1 dipindah ke cabang di luar scope → ditolak (cabang tak tercakup).
    w_user = DataScope.from_rows([(c, None, w1)])
    assert not row_in_scope(Warehouse, w_user, row(company_id=c, branch_id=b2, id=w1))
    assert row_in_scope(Warehouse, w_user, row(company_id=c, branch_id=None, id=w1))
    assert not row_in_scope(Warehouse, w_user, row(company_id=c, branch_id=None, id=w2))

    # Model lain dengan FK cabang + gudang: gudang dari cabang lain tidak "dipinjam" cabang b1.
    class Stock:
        __scope_columns__: ClassVar[dict[str, str]] = {
            "company": "company_id",
            "branch": "branch_id",
            "warehouse": "wh_id",
        }

    assert not row_in_scope(Stock, b1_user, row(company_id=c, branch_id=b1, wh_id=w2))
    both = DataScope.from_rows([(c, b1, None), (c, None, w2)])
    assert row_in_scope(Stock, both, row(company_id=c, branch_id=b1, wh_id=w2))
    assert not row_in_scope(Stock, both, row(company_id=c, branch_id=b2, wh_id=w2))
    assert not row_in_scope(Stock, both, row(company_id=None, branch_id=b1, wh_id=w2))
    # Company lain dengan id cabang/gudang yang "kebetulan" dalam scope ditolak.
    assert not row_in_scope(Stock, both, row(company_id=uuid7(), branch_id=b1, wh_id=w2))
    assert row_in_scope(Stock, DataScope.from_rows([(c, None, None)]), row(company_id=c, wh_id=w1))


def test_scope_criteria_ands_branch_and_warehouse_with_visible_company() -> None:
    c, b = uuid7(), uuid7()
    sql = _sql(Warehouse, DataScope.from_rows([(c, b, None)]))
    assert "warehouses.company_id IN" in sql and "warehouses.branch_id IN" in sql
    assert " AND " in sql


def test_tenant_context_scope_default_is_none_and_typed() -> None:
    with tenant_context(uuid7()) as ctx:
        assert ctx.scope is None
    scope = DataScope()
    with tenant_context(uuid7(), scope=scope) as ctx:
        assert ctx.scope is scope
    with pytest.raises(TypeError), tenant_context(uuid7(), scope="all"):  # type: ignore[arg-type]
        pass
