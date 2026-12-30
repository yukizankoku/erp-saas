"""`ModuleRegistry`: kumpulan manifest tervalidasi + urutan topologis (ADR 0012 §2)."""

from collections.abc import Callable, Iterable

from app.core.modules.manifest import KEY_RE, MENU_KEY_RE, MenuItem, ModuleManifest


class ManifestError(ValueError):
    """Manifest tak valid; `problems` memuat semua temuan (startup gagal, fail fast)."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("invalid module manifests: " + "; ".join(problems))
        self.problems = problems


def _menu_problems(
    manifest: ModuleManifest, is_view_permission: Callable[[str], bool], seen: set[str]
) -> Iterable[str]:
    def check(items: tuple[MenuItem, ...]) -> Iterable[str]:
        for item in items:
            label = f"{manifest.key}: menu {item.key!r}"
            if not MENU_KEY_RE.fullmatch(item.key):
                yield f"{label} has an invalid key"
            if item.key in seen:
                yield f"{label} is duplicated"
            seen.add(item.key)
            if not item.label:
                yield f"{label} has no label"
            if item.children:
                if item.route is not None or item.permission is not None or item.everyone:
                    yield f"{label} is a group: no route/permission allowed"
            elif item.route is None or (item.permission is None) is not item.everyone:
                yield f"{label} is a leaf: route and either permission or everyone are required"
            if item.permission is not None and not is_view_permission(item.permission):
                yield f"{label} permission {item.permission!r} is not a registered view permission"
            yield from check(item.children)

    yield from check(manifest.menu)


def _find_cycle(graph: dict[str, tuple[str, ...]]) -> list[str] | None:
    """Siklus pertama (jalur `a -> b -> a`) via DFS iteratif deterministik, atau None."""
    done: set[str] = set()
    for start in sorted(graph):
        if start in done:
            continue
        path: list[str] = []
        on_path: set[str] = set()
        stack = [(start, iter(sorted(graph[start])))]
        path.append(start)
        on_path.add(start)
        while stack:
            node, it = stack[-1]
            for nxt in it:
                if nxt not in graph:
                    continue
                if nxt in on_path:
                    return [*path[path.index(nxt) :], nxt]
                if nxt not in done:
                    path.append(nxt)
                    on_path.add(nxt)
                    stack.append((nxt, iter(sorted(graph[nxt]))))
                    break
            else:
                stack.pop()
                on_path.discard(node)
                path.pop()
                done.add(node)
    return None


class ModuleRegistry:
    def __init__(
        self,
        manifests: Iterable[ModuleManifest],
        *,
        is_view_permission: Callable[[str], bool],
    ) -> None:
        items = list(manifests)
        self._validate(items, is_view_permission)
        self._manifests = {m.key: m for m in items}
        self._order = self._toposort()

    @staticmethod
    def _validate(
        manifests: list[ModuleManifest], is_view_permission: Callable[[str], bool]
    ) -> None:
        problems: list[str] = []
        by_key: dict[str, ModuleManifest] = {}
        for m in manifests:
            if not KEY_RE.fullmatch(m.key):
                problems.append(f"module key {m.key!r} is invalid")
            if m.key in by_key:
                problems.append(f"duplicate module key {m.key!r}")
            by_key.setdefault(m.key, m)
        seen_menu: set[str] = set()
        for m in by_key.values():
            for dep in m.depends_on:
                if dep == m.key:
                    problems.append(f"{m.key}: depends on itself")
                elif dep not in by_key:
                    problems.append(f"{m.key}: missing dependency {dep!r}")
                elif m.core and not by_key[dep].core:
                    problems.append(f"{m.key}: core module depends on non-core module {dep!r}")
            problems.extend(_menu_problems(m, is_view_permission, seen_menu))
        cycle = _find_cycle({k: tuple(d for d in m.depends_on) for k, m in by_key.items()})
        if cycle is not None:
            problems.append("dependency cycle: " + " -> ".join(cycle))
        if problems:
            raise ManifestError(problems)

    def _toposort(self) -> tuple[str, ...]:
        """Dependensi lebih dulu; urutan stabil (alfabet) di antara yang setara."""
        remaining = {k: set(m.depends_on) for k, m in self._manifests.items()}
        order: list[str] = []
        while remaining:
            ready = sorted(k for k, deps in remaining.items() if not deps)
            order.extend(ready)
            for k in ready:
                del remaining[k]
            for deps in remaining.values():
                deps.difference_update(ready)
        return tuple(order)

    def get(self, key: str) -> ModuleManifest | None:
        return self._manifests.get(key)

    def keys(self) -> frozenset[str]:
        return frozenset(self._manifests)

    def core_keys(self) -> frozenset[str]:
        return frozenset(k for k, m in self._manifests.items() if m.core)

    def topological_order(self) -> tuple[str, ...]:
        return self._order

    def manifests(self) -> tuple[ModuleManifest, ...]:
        return tuple(self._manifests[k] for k in self._order)

    def dependents_of(self, key: str) -> frozenset[str]:
        """Modul yang langsung bergantung pada `key`."""
        return frozenset(k for k, m in self._manifests.items() if key in m.depends_on)
