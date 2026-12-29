"""Pembagian suite ke beberapa job CI (#292): `pytest --shard 1/3`.

Role database berlaku se-cluster, jadi test integrasi tidak boleh berjalan paralel pada satu
PostgreSQL. Tiap bagian memakai PostgreSQL sendiri. Dibagi per file, bukan per test, karena fixture
modul menyiapkan skema. Semua job mengoleksi seluruh suite lalu menghitung pembagian yang sama,
jadi file baru otomatis masuk tepat satu bagian tanpa daftar yang harus dirawat.
"""

from collections.abc import Mapping

# Satu test integrasi kira-kira selama 30 test unit (0,6 vs 0,02 detik di CI). Harness isolasi
# menyiapkan dua tenant dan memanggil endpoint berkali-kali: ±2,5 detik per test.
INTEGRATION_WEIGHT = 30
HEAVY = {"tests/integration/test_isolation.py": 120}


def parse_shard(value: str) -> tuple[int, int]:
    """`"2/3"` → `(2, 3)`; bagian dihitung mulai 1."""
    index, _, total = value.partition("/")
    if not (index.isdecimal() and total.isdecimal() and 1 <= int(index) <= int(total)):
        raise ValueError(f"--shard harus berbentuk N/TOTAL dengan 1 <= N <= TOTAL: {value!r}")
    return int(index), int(total)


def assign(counts: Mapping[str, int], total: int) -> dict[str, int]:
    """File → nomor bagian: file terberat lebih dulu, ke bagian yang paling ringan."""

    def weight(path: str) -> int:
        default = INTEGRATION_WEIGHT if "/integration/" in path else 1
        return counts[path] * HEAVY.get(path, default)

    loads = [0] * total
    shards: dict[str, int] = {}
    for path in sorted(counts, key=lambda p: (-weight(p), p)):
        lightest = loads.index(min(loads))
        loads[lightest] += weight(path)
        shards[path] = lightest + 1
    return shards
