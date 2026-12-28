"""Perulangan impor (CORE-IMX-04/05): simpan baris valid satu per satu, kumpulkan semua galat.

Modul ini tidak menyentuh DB. Simulasi dan eksekusi memakai jalan yang sama, jadi simulasi menemukan
galat yang sama (kode bentrok, kuota, izin per baris); bedanya pemanggil me-ROLLBACK transaksi bila
simulasi, atau bila `accepted()` bernilai False.
"""

import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from app.framework.imx.validate import RowResult

ImportMode = Literal["all_or_nothing", "skip_errors"]
Stopped = Literal["errors", "time"]


@dataclass(frozen=True, slots=True)
class RowIssue:
    row: int  # nomor baris spreadsheet (judul = 1)
    column: str | None  # kunci kolom; None = seluruh baris
    code: str


@dataclass(slots=True)
class ImportOutcome:
    total: int = 0
    created: int = 0
    updated: int = 0
    failed: int = 0
    issues: list[RowIssue] = field(default_factory=list)
    stopped: Stopped | None = None  # berhenti di tengah: hasil tidak lengkap, jangan disimpan

    def accepted(self, mode: ImportMode) -> bool:
        """Boleh di-commit? `skip_errors` menerima baris yang berhasil saja."""
        if self.stopped is not None or not self.created + self.updated:
            return False
        return mode == "skip_errors" or not self.failed


async def run_import(
    rows: Sequence[RowResult],
    save: Callable[[RowResult], Awaitable[list[RowIssue]]],
    *,
    max_save_failures: int,
    max_issues: int,
    deadline: float,
) -> ImportOutcome:
    """`save` menyimpan satu baris valid dan mengembalikan galatnya (kosong = tersimpan; tidak
    meninggalkan tulisan bila gagal). `deadline` = `time.monotonic()`."""
    out = ImportOutcome(total=len(rows))
    save_failures = 0
    for row in rows:
        if len(out.issues) >= max_issues:
            out.stopped = "errors"
            break
        if not row.ok:
            out.failed += 1
            out.issues += [RowIssue(row.row_number, key, code) for key, code in row.errors]
            continue
        if time.monotonic() > deadline:
            out.stopped = "time"
            break
        issues = await save(row)
        if not issues:
            if row.action == "update":
                out.updated += 1
            else:
                out.created += 1
            continue
        out.failed += 1
        out.issues += issues
        save_failures += 1
        if save_failures >= max_save_failures:
            out.stopped = "errors"
            break
    return out
