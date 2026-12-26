"""Orkestrasi impor murni (CORE-IMX-05/06): dry-run, all-or-nothing, skip-errors.

Pemanggil bertanggung jawab atas transaksi/savepoint DB: bila `apply` melempar galat pada mode
`all_or_nothing`, exception diteruskan dan pemanggil WAJIB rollback seluruh transaksi. `apply`
dipanggil berurutan hanya untuk baris valid; `dry_run` tidak pernah memanggilnya.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from app.framework.imx.validate import RowResult

ImportMode = Literal["all_or_nothing", "skip_errors"]


@dataclass(frozen=True)
class ImportReport:
    mode: ImportMode
    dry_run: bool
    created: int  # pada dry_run: jumlah yang AKAN dibuat
    updated: int
    skipped: int  # baris valid yang tidak diterapkan (mis. all_or_nothing ada galat)
    error: int
    total: int

    @property
    def applied(self) -> int:
        return 0 if self.dry_run else self.created + self.updated


def run_import(
    rows: Sequence[RowResult],
    *,
    mode: ImportMode = "all_or_nothing",
    dry_run: bool = False,
    apply: Callable[[RowResult], None],
) -> ImportReport:
    if mode not in ("all_or_nothing", "skip_errors"):
        raise ValueError(f"unknown mode: {mode}")
    valid = [r for r in rows if r.ok]
    n_error = len(rows) - len(valid)
    blocked = mode == "all_or_nothing" and n_error > 0
    to_apply = [] if blocked else valid
    if not dry_run:
        for r in to_apply:
            apply(r)
    return ImportReport(
        mode=mode,
        dry_run=dry_run,
        created=sum(1 for r in to_apply if r.action == "create"),
        updated=sum(1 for r in to_apply if r.action == "update"),
        skipped=len(valid) - len(to_apply),
        error=n_error,
        total=len(rows),
    )
