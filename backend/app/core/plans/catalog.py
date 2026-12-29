"""Katalog paket = kode, sumber kebenaran entitlement (ADR 0020 §1-§2).

Perubahan angka = PR + review + deploy. Tidak ada tabel katalog yang bisa diubah runtime; DB hanya
menyimpan `plan_code` (CHECK di migrasi 0018 harus sama dengan `PLAN_CODES`, dijaga meta-test).
`None` = tanpa batas (hanya Enterprise). `modules` = allowlist modul **non-core**
(core selalu aktif).
"""

from dataclasses import dataclass, fields
from datetime import timedelta
from typing import Final

from app.core.plans.generated_modules import GENERATED_MODULES

MiB: Final = 1024 * 1024
GiB: Final = 1024 * MiB


@dataclass(frozen=True, slots=True)
class Entitlements:
    """Kumpulan kunci tertutup (ADR 0020 §2). Menambah kunci = ubah di sini + semua paket + test."""

    max_users: int | None
    max_companies: int | None
    max_branches: int | None
    max_warehouses: int | None
    attachment_bytes: int | None
    audit_retention_days: int | None
    import_max_rows: int | None
    modules: frozenset[str]


# Kunci batas numerik (semua kecuali `modules`), urut deklarasi.
LIMIT_KEYS: Final[tuple[str, ...]] = tuple(
    f.name for f in fields(Entitlements) if f.name != "modules"
)
ENTITLEMENT_KEYS: Final[tuple[str, ...]] = (*LIMIT_KEYS, "modules")


@dataclass(frozen=True, slots=True)
class Plan:
    code: str
    entitlements: Entitlements
    # Hanya paket trial; durasi juga dikunci di fungsi SQL `platform_start_trial` (migrasi 0021).
    trial_days: int | None = None

    @property
    def trial_duration(self) -> timedelta | None:
        return timedelta(days=self.trial_days) if self.trial_days is not None else None


# Semua modul Fase 1 = core; modul non-core berasal dari `scripts/new_module.py` (ADR 0021) dan
# otomatis masuk Starter/Business/Enterprise, tidak Trial. Pembagian modul per paket = keputusan PO
# sebelum modul pertama dirilis;
# meta-test memaksa Business/Enterprise memuat semua modul non-core dan Trial ⊂ registry non-core.
_ALL_NON_CORE_MODULES: Final[frozenset[str]] = GENERATED_MODULES

TRIAL = Plan(
    code="trial",
    # Keputusan PO 1, 3 & 11 (ADR 0020): 30 hari (diubah PO 26 Des 2026 dari 14), 5 user,
    # 1 company, 2 branch, 2 gudang, 200 MB,
    # import 1.000 baris, retensi audit (visibilitas) 90 hari, modul = modul Fase 2 inti.
    entitlements=Entitlements(
        max_users=5,
        max_companies=1,
        max_branches=2,
        max_warehouses=2,
        attachment_bytes=200 * MiB,
        audit_retention_days=90,
        import_max_rows=1_000,
        # Belum ada modul Fase 2 terdaftar → kosong; isi dengan modul Fase 2 inti saat tersedia.
        modules=frozenset(),
    ),
    trial_days=30,
)

# Angka disetujui PO 26 Des 2026 (ADR 0020 Keputusan PO 8). Penegakan: tugas lanjutan 3-6.
STARTER = Plan(
    code="starter",
    entitlements=Entitlements(
        max_users=10,
        max_companies=1,
        max_branches=5,
        max_warehouses=5,
        attachment_bytes=2 * GiB,
        audit_retention_days=180,
        import_max_rows=5_000,
        modules=_ALL_NON_CORE_MODULES,
    ),
)

# Angka disetujui PO 26 Des 2026 (ADR 0020 Keputusan PO 8); sengaja longgar: paket backfill tenant
# lama (Keputusan PO 2) tidak boleh membuat tenant yang ada tiba-tiba terbatas.
BUSINESS = Plan(
    code="business",
    entitlements=Entitlements(
        max_users=50,
        max_companies=5,
        max_branches=20,
        max_warehouses=20,
        attachment_bytes=10 * GiB,
        audit_retention_days=365,
        import_max_rows=10_000,
        modules=_ALL_NON_CORE_MODULES,
    ),
)

ENTERPRISE = Plan(
    code="enterprise",
    entitlements=Entitlements(
        max_users=None,
        max_companies=None,
        max_branches=None,
        max_warehouses=None,
        attachment_bytes=None,
        audit_retention_days=None,
        import_max_rows=None,
        modules=_ALL_NON_CORE_MODULES,
    ),
)

PLANS: Final[dict[str, Plan]] = {p.code: p for p in (TRIAL, STARTER, BUSINESS, ENTERPRISE)}
# Urutan stabil; dipakai CHECK `plan_code` di migrasi 0018 (disalin literal, dijaga meta-test).
PLAN_CODES: Final[tuple[str, ...]] = tuple(PLANS)

STATUSES: Final[tuple[str, ...]] = ("trial", "active", "read_only", "archived", "purge_pending")

# Fail-closed (ADR 0020 §4): semua batas 0, tanpa modul non-core.
EMPTY_ENTITLEMENTS: Final = Entitlements(
    max_users=0,
    max_companies=0,
    max_branches=0,
    max_warehouses=0,
    attachment_bytes=0,
    audit_retention_days=0,
    import_max_rows=0,
    modules=frozenset(),
)
