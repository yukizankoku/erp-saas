"""Pembagian suite CI: tiap file masuk tepat satu bagian, dan bebannya seimbang."""

from pathlib import Path

import pytest

from tests.sharding import HEAVY, INTEGRATION_WEIGHT, assign, parse_shard

COUNTS = {f"tests/integration/test_{i}.py": 5 + i % 7 for i in range(40)} | {
    f"tests/test_{i}.py": 10 + i for i in range(30)
}


@pytest.mark.parametrize("total", [1, 2, 3, 5])
def test_every_file_lands_in_exactly_one_shard(total: int) -> None:
    shards = assign(COUNTS, total)
    assert shards.keys() == COUNTS.keys()
    assert set(shards.values()) == set(range(1, total + 1))
    # urutan koleksi tidak mengubah hasil: tiap job CI menghitungnya sendiri-sendiri
    assert assign(dict(reversed(COUNTS.items())), total) == shards


def test_shards_are_balanced_by_weight() -> None:
    loads = {1: 0, 2: 0, 3: 0}
    for path, shard in assign(COUNTS, 3).items():
        loads[shard] += COUNTS[path] * (INTEGRATION_WEIGHT if "/integration/" in path else 1)
    assert max(loads.values()) < 1.05 * min(loads.values())


def test_heavy_files_still_exist() -> None:
    backend = Path(__file__).parents[1]
    assert [path for path in HEAVY if not (backend / path).is_file()] == []


def test_shard_option_is_validated() -> None:
    assert parse_shard("2/3") == (2, 3)
    for bad in ("", "3", "0/3", "4/3", "1/0", "a/b", "-1/3", "1/3/5"):
        with pytest.raises(ValueError, match="N/TOTAL"):
            parse_shard(bad)
