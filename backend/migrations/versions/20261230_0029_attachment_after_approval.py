"""Tanda "ditambah setelah disetujui" pada lampiran (#319, ADR 0009)

Lampiran lama mulai tanpa tanda. Downgrade membuang tandanya; berkasnya tidak berubah.

Revision ID: 0029
Revises: 0028
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "attachments",
        sa.Column(
            "added_after_approval", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_column("attachments", "added_after_approval")
