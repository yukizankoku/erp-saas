"""Lingkungan migrasi Alembic (async).

Migrasi memakai koneksi *direct* (bukan pooled) — PRD §6.7. Database tujuan hanya dari koneksi
pemanggil, `-x db_url=...`, atau env proses DATABASE_URL_UNPOOLED → DATABASE_URL_DIRECT →
DATABASE_URL — **tidak** dari Settings/.env.local (`app/core/migration_target.py`). Tujuan dicetak
ke stderr (tanpa password) sebelum migrasi berjalan.
"""

import asyncio
import os
import re
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import email_outbox as _email_outbox  # noqa: F401

# Import model semua modul di sini agar terdeteksi autogenerate (diisi mulai Fase 1).
from app.core.adapters import pg_jobs as _pg_jobs  # noqa: F401
from app.core.db import Base, to_async_url
from app.core.migration_target import describe_target, select_migration_target
from app.core.plans import models as _plans_models  # noqa: F401
from app.framework.attachments import models as _attachment_models  # noqa: F401
from app.framework.audit import models as _audit_models  # noqa: F401
from app.framework.custom_fields import models as _custom_field_models  # noqa: F401
from app.modules import generated
from app.modules.accounting import models as _accounting_models  # noqa: F401
from app.modules.approval import models as _approval_models  # noqa: F401
from app.modules.auth import models as _auth_models  # noqa: F401
from app.modules.currency import models as _currency_models  # noqa: F401
from app.modules.enablement import models as _enablement_models  # noqa: F401
from app.modules.iam import models as _iam_models  # noqa: F401
from app.modules.notifications import models as _notifications_models  # noqa: F401
from app.modules.numbering import models as _numbering_models  # noqa: F401
from app.modules.org import models as _org_models  # noqa: F401
from app.modules.views import models as _views_models  # noqa: F401

generated.load_models()

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def include_object(object, name, type_, reflected, compare_to):  # type: ignore[no-untyped-def]
    """Partisi `audit_log_*` dikelola helper SQL (migrasi 0009), bukan metadata model."""
    return not (
        type_ == "table" and reflected and re.fullmatch(r"audit_log_(y\d{4}m\d{2}|default)", name)
    )


def _database_url() -> str:
    target = select_migration_target(os.environ, context.get_x_argument(as_dictionary=True))
    print(
        f"alembic: database tujuan {describe_target(target.url)} (sumber: {target.source})",
        file=sys.stderr,
    )
    return to_async_url(target.url)


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection) -> None:  # type: ignore[no-untyped-def]
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_database_url())
    async with engine.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
elif (connection := config.attributes.get("connection")) is not None:
    # Dipanggil dari kode (mis. meta-test RLS) dengan koneksi milik pemanggil: URL tidak dibaca
    # sama sekali sehingga migrasi pasti berjalan di database pemanggil.
    _do_run_migrations(connection)
else:
    asyncio.run(run_migrations_online())
