"""Template role bawaan (CORE-IAM-03, ADR 0008 §8): pola `*` per segmen, diekspansi saat seeding.

Pola untuk modul yang belum terdaftar mengekspansi ke kosong; sementara hanya `org.*.view` yang
berlaku. Nama tersimpan = nama PRD; UI melokalkan berdasarkan `template_key`.
"""

from dataclasses import dataclass

from app.core.iam.registry import PermissionRegistry


@dataclass(frozen=True, slots=True)
class RoleTemplate:
    key: str
    name: str
    description: str
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    grants_all: bool = False

    def expand(self, registry: PermissionRegistry) -> list[str]:
        """Kode permission terurut dari pola (`include` dikurangi `exclude`)."""
        granted: set[str] = set()
        for pattern in self.include:
            granted |= registry.expand(pattern)
        for pattern in self.exclude:
            granted -= registry.expand(pattern)
        return sorted(granted)


TEMPLATES: tuple[RoleTemplate, ...] = (
    RoleTemplate("owner", "Owner", "Pemilik tenant: semua izin.", grants_all=True),
    RoleTemplate(
        "admin",
        "Admin",
        "Administrator: semua izin kecuali penghapusan permanen.",
        include=("*.*.*",),
        exclude=("*.*.purge",),
    ),
    RoleTemplate(
        "finance", "Finance", "Keuangan & akuntansi.", include=("org.*.view", "acc.*.*", "fin.*.*")
    ),
    RoleTemplate("sales", "Sales", "Penjualan.", include=("org.*.view", "sls.*.*", "crm.*.*")),
    RoleTemplate("purchasing", "Purchasing", "Pembelian.", include=("org.*.view", "pur.*.*")),
    RoleTemplate("warehouse", "Gudang", "Persediaan & gudang.", include=("org.*.view", "inv.*.*")),
    RoleTemplate("cashier", "Kasir", "Kasir POS.", include=("org.*.view", "pos.*.*")),
    RoleTemplate("hr", "HR", "SDM & penggajian.", include=("org.*.view", "hr.*.*")),
    RoleTemplate("employee", "Karyawan", "Akses swalayan karyawan.", include=("org.*.view",)),
    RoleTemplate("driver", "Driver", "Pengemudi pengiriman.", include=("org.*.view",)),
)
