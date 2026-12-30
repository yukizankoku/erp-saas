"""Unit registry modul & menu (CORE-MOD-01/03, ADR 0012), tanpa database."""

from collections.abc import Callable

import pytest
from fastapi import APIRouter, Depends, FastAPI

from app.core.iam.registry import registry as permission_registry
from app.core.modules.manifest import MenuItem, ModuleManifest
from app.core.modules.registry import ManifestError, ModuleRegistry
from app.framework.ui_meta import permission_code, ui_models
from app.main import create_app
from app.modules.enablement.guard import MODULE_ATTR, require_module
from app.modules.enablement.schemas import MenuNodeRead
from app.modules.enablement.service import build_menu
from app.modules.generated import GENERATED_MODULES
from app.modules.iam.access import require_permission
from app.modules.registry import MANIFESTS, load_module_registry, module_registry
from tests.test_route_access_meta import _walk, api_routes


def view_ok(code: str) -> bool:
    return code in {"a.x.view", "b.x.view"}


def mf(key: str, *deps: str, core: bool = False, menu: tuple[MenuItem, ...] = ()) -> ModuleManifest:
    return ModuleManifest(
        key=key, name=f"module.{key}", version="1", icon="i", core=core, depends_on=deps, menu=menu
    )


def build(*manifests: ModuleManifest, ok: Callable[[str], bool] = view_ok) -> ModuleRegistry:
    return ModuleRegistry(manifests, is_view_permission=ok)


def test_real_manifests_load_and_order_dependencies_first() -> None:
    order = module_registry.topological_order()
    assert set(order) == {
        "auth",
        "org",
        "iam",
        "audit",
        "numbering",
        "enablement",
        "recycle",
        "currency",
        "notifications",
        "fields",
        "attachments",
        "approval",
        "meta",
        "plans",
        "views",
    } | set(GENERATED_MODULES)
    assert order.index("auth") < order.index("iam") and order.index("org") < order.index(
        "numbering"
    )
    assert {m.key for m in MANIFESTS if not m.core} == set(GENERATED_MODULES)
    assert load_module_registry().topological_order() == order


def test_app_startup_fails_fast_on_broken_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.modules.registry as reg

    bad = mf("zzz", "ghost")
    with pytest.raises(ManifestError, match="missing dependency 'ghost'"):
        reg.load_module_registry((*MANIFESTS, bad))
    assert create_app() is not None  # manifest asli tetap valid


def test_missing_dependency_duplicate_and_self_dependency() -> None:
    with pytest.raises(ManifestError) as err:
        build(mf("a", "ghost"), mf("b"), mf("b"), mf("c", "c"))
    text = " | ".join(err.value.problems)
    assert "a: missing dependency 'ghost'" in text
    assert "duplicate module key 'b'" in text
    assert "c: depends on itself" in text


def test_cycle_is_detected_and_path_reported() -> None:
    with pytest.raises(ManifestError) as err:
        build(mf("a", "b"), mf("b", "c"), mf("c", "a"), mf("d"))
    assert "dependency cycle: a -> b -> c -> a" in err.value.problems


def test_core_module_cannot_depend_on_non_core() -> None:
    with pytest.raises(ManifestError, match="core module depends on non-core module 'opt'"):
        build(mf("opt"), mf("base", "opt", core=True))
    build(mf("opt", "base"), mf("base", core=True))  # sebaliknya boleh


def test_menu_permission_must_be_registered_view_permission() -> None:
    leaf = MenuItem(key="a.x", label="l", route="/x", permission="a.x.view")
    build(mf("a", menu=(leaf,)))
    for bad in (
        MenuItem(key="a.y", label="l", route="/y", permission="a.y.view"),  # tak terdaftar
        MenuItem(key="a.y", label="l", route="/y"),  # daun tanpa permission
        MenuItem(key="a.y", label="l", route="/y", permission="a.x.view", everyone=True),
        MenuItem(key="a.y", label="l", everyone=True, children=(leaf,)),
        MenuItem(key="a.y", label="l", route="/y", permission="a.x.view", children=(leaf,)),
        leaf,  # menu key duplikat
    ):
        with pytest.raises(ManifestError):
            build(mf("a", menu=(leaf, bad)) if bad is leaf else mf("a", menu=(bad,)))


def test_real_menu_permissions_exist_in_catalog() -> None:
    for manifest in module_registry.manifests():
        for item in manifest.menu_items():
            if item.permission:
                assert permission_registry.is_registered(item.permission)
                assert item.permission.endswith(".view")


def test_menu_models_have_metadata_and_the_same_view_permission() -> None:
    """Halaman generik memuat metadata model: menu tanpa pasangan itu hanya membuka pesan galat."""
    models = ui_models()
    for manifest in module_registry.manifests():
        for item in manifest.menu_items():
            if item.model:
                ui, _ = models[item.model]
                assert item.permission == permission_code(ui, "view")


def test_menu_passes_the_page_model_to_the_client() -> None:
    leaf = MenuItem(key="a.x", label="l", route="/x", permission="a.x.view", model="a.x")
    (node,) = build_menu(build(mf("a", menu=(leaf,))), {"a"}, {"a.x.view"})
    assert MenuNodeRead.from_node(node).model == "a.x"


def tree() -> ModuleRegistry:
    def leaf(key: str, order: int) -> MenuItem:
        return MenuItem(key=key, label=key, order=order, route=f"/{key}", permission=f"{key}.view")

    perms = {"a.one.view", "a.two.view", "b.one.view"}
    return ModuleRegistry(
        [
            mf(
                "a",
                menu=(
                    MenuItem(
                        key="a", label="a", order=20, children=(leaf("a.two", 2), leaf("a.one", 1))
                    ),
                ),
            ),
            mf("b", menu=(leaf("b.one", 5),)),
        ],
        is_view_permission=lambda c: c in perms,
    )


def names(nodes: list) -> list:  # type: ignore[type-arg]
    return [(n.key, names(list(n.children)) if n.children else None) for n in nodes]


def test_menu_filters_by_enabled_modules_and_permissions_sorted_and_prunes_groups() -> None:
    reg = tree()
    full = build_menu(reg, {"a", "b"}, {"a.one.view", "a.two.view", "b.one.view"})
    assert names(full) == [("b.one", None), ("a", [("a.one", None), ("a.two", None)])]
    assert names(build_menu(reg, {"a"}, {"a.one.view", "b.one.view"})) == [("a", [("a.one", None)])]
    assert names(build_menu(reg, {"a", "b"}, {"a.one.create"})) == []  # bukan `view`
    assert build_menu(reg, {"a", "b"}, {"b.one.view"})[0].module == "b"
    assert build_menu(reg, set(), {"a.one.view"}) == []  # grup kosong dibuang


def test_personal_page_is_in_every_members_menu_without_a_permission() -> None:
    page = MenuItem(key="a.mine", label="l", route="/mine", everyone=True)
    reg = build(mf("a", core=False, menu=(page,)))
    assert names(build_menu(reg, {"a"}, set())) == [("a.mine", None)]
    assert build_menu(reg, set(), set()) == []  # modul nonaktif tetap tersembunyi
    # Preferensi notifikasi milik sendiri (#377, keputusan PO).
    real = build_menu(module_registry, {"notifications"}, set())
    assert [(n.key, n.route) for n in real] == [
        ("notifications.preferences", "/notifications/preferences")
    ]


def _module_prefix(manifest: ModuleManifest) -> str:
    return f"app.modules.{manifest.key}."


MODULE_TAG_PREFIX = "module:"


def non_core_route_violations(app: FastAPI, reg: ModuleRegistry) -> list[str]:
    """Rute milik modul non-core tanpa `require_module(<modul itu>)`.

    Kepemilikan: endpoint di paket `app.modules.<key>.` ATAU tag rute `module:<key>` (wajib dipakai
    bila router modul non-core dipasang dari luar paketnya). Konvensi: ADR 0012 §4.
    """
    problems = []
    for route in api_routes(app):
        endpoint_module = getattr(route.original_route.endpoint, "__module__", "")
        by_tag = {
            t.removeprefix(MODULE_TAG_PREFIX) for t in (route.tags or ()) if isinstance(t, str)
        }
        owner = next(
            (
                m
                for m in reg.manifests()
                if endpoint_module.startswith(_module_prefix(m)) or m.key in by_tag
            ),
            None,
        )
        if owner is None or owner.core:
            continue
        deps = list(_walk(route.dependant))
        keys = [getattr(d.call, MODULE_ATTR, None) for d in deps]
        label = f"{route.path} ({owner.key})"
        if owner.key not in keys:
            problems.append(f"{label}: tanpa require_module({owner.key!r})")
            continue
        # urutan: require_module harus setelah require_permission (yang menetapkan konteks)
        from app.core.iam.markers import ACCESS_ATTR

        first_access = next(
            (i for i, d in enumerate(deps) if getattr(d.call, ACCESS_ATTR, None)), None
        )
        if first_access is None:
            problems.append(f"{label}: tanpa penanda akses (require_permission)")
        elif keys.index(owner.key) < first_access:
            problems.append(f"{label}: require_module sebelum require_permission")
    return problems


def test_every_route_of_a_non_core_module_uses_require_module() -> None:
    assert non_core_route_violations(create_app(), module_registry) == []  # aktif saat ada rute


def test_meta_test_detects_unguarded_and_misordered_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = ModuleRegistry([mf("tests", core=False)], is_view_permission=view_ok)
    # modul "tests" non-core: endpoint di modul `tests.*`? Sesuaikan prefix ke modul uji ini.
    monkeypatch.setattr(
        "tests.test_module_registry._module_prefix", lambda m: "tests.test_module_registry"
    )
    app = FastAPI()
    router = APIRouter()
    perm = require_permission("org.company.view")

    @router.get("/bare", dependencies=[Depends(perm)])
    async def bare() -> None: ...

    @router.get("/ok")
    async def ok(
        _a: None = Depends(perm), _m: None = Depends(require_module("tests", registry=reg))
    ) -> None: ...

    @router.get("/misordered")
    async def misordered(
        _m: None = Depends(require_module("tests", registry=reg)), _a: None = Depends(perm)
    ) -> None: ...

    app.include_router(router)
    assert non_core_route_violations(app, reg) == [
        "/bare (tests): tanpa require_module('tests')",
        "/misordered (tests): require_module sebelum require_permission",
    ]


def test_meta_test_detects_route_registered_outside_package_via_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = ModuleRegistry([mf("tests", core=False)], is_view_permission=view_ok)
    app = FastAPI()
    perm = require_permission("org.company.view")

    @app.get("/elsewhere", tags=["module:tests"])
    async def elsewhere(_a: None = Depends(perm)) -> None: ...

    # endpoint di paket `tests.*` bukan `app.modules.tests.*`: hanya tag yang menandainya
    assert non_core_route_violations(app, reg) == [
        "/elsewhere (tests): tanpa require_module('tests')"
    ]


def test_require_module_rejects_unregistered_key() -> None:
    with pytest.raises(ValueError, match="not registered"):
        require_module("ghost")
