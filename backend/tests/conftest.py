"""Opsi `--shard N/TOTAL` untuk CI; tanpa opsi itu seluruh suite berjalan seperti biasa."""

from collections import Counter

import pytest

from tests.sharding import assign, parse_shard


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--shard", metavar="N/TOTAL", help="jalankan satu bagian suite (per file)")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    value = config.getoption("--shard")
    if value is None:
        return
    try:
        index, total = parse_shard(value)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from None
    paths = {item: item.path.relative_to(config.rootpath).as_posix() for item in items}
    shards = assign(Counter(paths.values()), total)
    config.hook.pytest_deselected(items=[i for i in items if shards[paths[i]] != index])
    items[:] = [i for i in items if shards[paths[i]] == index]
