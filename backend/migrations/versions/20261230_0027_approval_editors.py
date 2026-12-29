"""Kolom `approval_editors` pada kontak: siapa yang mengubah isi sejak persetujuan terakhir (#310)

Data lama mulai dari daftar kosong; pembuatnya tetap ditolak lewat `created_by`. Downgrade membuang
catatan itu, jadi penyunting bisa menyetujui perubahannya sendiri lagi.

Revision ID: 0027
Revises: 0026
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "contacts",
        sa.Column(
            "approval_editors",
            postgresql.ARRAY(sa.Uuid()),
            server_default=sa.text("'{}'::uuid[]"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("contacts", "approval_editors")
