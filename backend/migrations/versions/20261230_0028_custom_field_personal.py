"""Tanda "data pribadi" pada definisi field kustom (#318, ADR 0014 §14)

Nilai field bertanda ini disamarkan di log audit. Definisi lama mulai tanpa tanda, dan baris audit
yang sudah tertulis tidak berubah. Downgrade membuang tandanya: nilai kembali tercatat apa adanya.

Revision ID: 0028
Revises: 0027
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "custom_field_definitions",
        sa.Column("personal", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("custom_field_definitions", "personal")
