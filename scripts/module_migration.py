"""Tulis migrasi awal modul hasil generate dari metadata modelnya (dipanggil `new_module.py`).

    python scripts/module_migration.py <keluaran> <modul> <revisi> <revisi sebelumnya> <tabel,...>

Dijalankan sebagai proses terpisah dengan direktori kerja `backend/`, supaya model yang baru ditulis
dimuat bersih. Tidak menyentuh database.
"""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from alembic.autogenerate import render_python_code
from alembic.operations import ops

import app.main  # noqa: F401  # memuat semua modul, termasuk yang baru
from app.core.db import Base
from app.modules.registry import registry

TEMPLATE = '''"""Modul {module}: tabel, RLS, dan izin role Admin tenant lama (ADR 0021)

Downgrade menghapus tabelnya beserta isinya. Izin role, log audit, lampiran, definisi field kustom,
seri nomor, dan pengajuan milik modul ini tidak ikut dihapus.

Revision ID: {revision}
Revises: {down}
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.iam.admin_sync import grant_to_admin_roles
from app.core.tenancy.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "{revision}"
down_revision: str | None = "{down}"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = {tables!r}
ADMIN_PERMISSIONS = {permissions!r}
GRANT_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    GRANT SELECT, INSERT, UPDATE, DELETE ON {joined} TO app_runtime;
  END IF;
END $$
"""


{upgrade}
    for table in TABLES:
        enable_tenant_rls(table)
    op.execute(GRANT_SQL)
    if not op.get_context().as_sql:
        grant_to_admin_roles(op.get_bind(), ADMIN_PERMISSIONS, source="migration:{revision}")


def downgrade() -> None:
    """Izin Admin tidak dicabut: tidak bisa dibedakan dari yang diberikan tenant sendiri."""
    for table in reversed(TABLES):
        disable_tenant_rls(table)
        op.drop_table(table)
'''


def main(argv: list[str]) -> int:
    path, module, revision, down, names = Path(argv[0]), *argv[1:5]
    wanted = set(names.split(","))
    tables = [t for t in Base.metadata.sorted_tables if t.name in wanted]
    assert {t.name for t in tables} == wanted
    steps: list[ops.MigrateOperation] = []
    for table in tables:
        steps.append(ops.CreateTableOp.from_table(table))
        steps += [
            ops.CreateIndexOp.from_index(i)
            for i in sorted(table.indexes, key=lambda i: str(i.name))
        ]
    body = render_python_code(ops.UpgradeOps(steps), render_as_batch=False)
    body = body.replace("astext_type=Text()", "astext_type=sa.Text()")
    permissions = sorted(c for c in registry.codes() if c.startswith(f"{module}."))
    content = TEMPLATE.format(
        module=module,
        revision=revision,
        down=down,
        tables=tuple(t.name for t in tables),
        joined=", ".join(t.name for t in tables),
        permissions=tuple(permissions),
        upgrade="def upgrade() -> None:\n    " + body,
    )
    path.write_text(content, "utf-8")
    for step in (["check", "--fix", "--select", "F401,I"], ["format"]):
        subprocess.run([sys.executable, "-m", "ruff", *step, "-q", str(path)], check=True)  # noqa: S603
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
