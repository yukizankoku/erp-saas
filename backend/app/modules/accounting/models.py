"""Model akuntansi di luar hasil generate: tanggal kunci periode (ACC-04), jurnal dan barisnya
(ACC-02), serta pemetaan peran akun (ACC-03). ADR 0023 §4."""

from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.record import NOT_DELETED, BaseRecord, tenant_fk, tenant_fk_column
from app.framework.ui_meta import (
    ActionUI,
    Endpoints,
    FieldUI,
    LinesUI,
    ModelUI,
    StateUI,
    WorkflowUI,
)
from app.modules.accounting import journal_schemas
from app.modules.accounting.generated import models as _generated_models  # noqa: F401 - target FK
from app.modules.accounting.schemas import REASON_MAX


class PeriodLock(BaseRecord, Base):
    """Satu baris per perusahaan: semua tanggal sampai `locked_until` tertutup (NULL = terbuka).
    Riwayat dan alasannya ada di log audit."""

    __tablename__ = "accounting_period_locks"
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __table_args__ = (
        # Pengaturan: ikut hilang saat perusahaannya dihapus permanen (ADR 0013 §5, #323).
        tenant_fk("companies", "company_id", ondelete="CASCADE"),
        Index(
            "uq_accounting_period_locks_company",
            "tenant_id",
            "company_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        CheckConstraint(
            "locked_until = (date_trunc('month', locked_until::timestamp) "
            "+ interval '1 month - 1 day')::date",
            name="month_end",
        ),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    locked_until: Mapped[date | None] = mapped_column(Date)
    reason: Mapped[str | None] = mapped_column(String(REASON_MAX))


class Journal(BaseRecord, Base):
    """Jurnal umum. Trigger database (migrasi 0040) menjaga aturan ini juga untuk SQL langsung:

    - jurnal selalu lahir `draft`. Yang memposting menyimpan jurnal dan barisnya dulu (flush), lalu
      mengisi `status`, `number`, `posted_at` dalam satu UPDATE;
    - saat diposting: minimal dua baris, debit = kredit, tanpa akun kelompok;
    - setelah terposting tidak ada kolom yang bisa berubah, jadi `amend_posted` pun ditolak. Jurnal
      yang dibalik dikenali dari `reversal_of_id` milik jurnal baliknya.
    """

    __tablename__ = "accounting_journals"
    # Draft yang dihapus tetap disimpan: role aplikasi tanpa DELETE. Di Recycle Bin belum terlihat
    # siapa pun sampai izinnya ada (`__recycle_permissions__`).
    __recyclable__ = True
    __purge_exempt__ = True
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __recycle_children__ = ("accounting_journal_lines",)
    __posted_statuses__ = frozenset({"posted"})
    __document_links__ = ("reversal_of_id",)
    # Bukan sumber daya terdaftar (tanpa `code`); `__ui__` untuk grammar daftar dan metadata.
    __ui__: ClassVar[ModelUI] = ModelUI(
        key="accounting.journal",
        read_schema=journal_schemas.JournalRead,
        create_schema=journal_schemas.JournalCreate,
        update_schema=journal_schemas.JournalUpdate,
        endpoints=Endpoints(base="/accounting/journals"),
        title_field="number",
        list_columns=("number", "entry_date", "memo", "status"),
        searchable=("number", "memo"),
        sortable=("number", "entry_date"),
        filterable=("company_id", "entry_date", "number", "status", "source_type"),
        fields={
            "company_id": FieldUI(ref="org.company"),
            "memo": FieldUI(widget="textarea"),
            "source_id": FieldUI(hidden=True),
            "source_event": FieldUI(hidden=True),
            "reversal_of_id": FieldUI(hidden=True),
            "posted_by": FieldUI(hidden=True),
        },
        workflow=WorkflowUI(
            field="status",
            states=(
                StateUI("draft", "enum.accounting.journal.status.draft"),
                StateUI("posted", "enum.accounting.journal.status.posted", "success", locked=True),
            ),
            actions=(
                ActionUI(
                    "post",
                    "accounting.journal.approve",
                    ("draft",),
                    "posted",
                    risky=True,
                    endpoint="post",
                ),
            ),
        ),
        lines=LinesUI(
            table="accounting_journal_lines",
            input_schema=journal_schemas.JournalLineIn,
            read_schema=journal_schemas.JournalLineRead,
            fields={"account_id": FieldUI(ref="accounting.account")},
            min=2,
            totals=("debit", "credit"),
            balanced=True,
        ),
    )
    __table_args__ = (
        tenant_fk("companies", "company_id", ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "company_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "reversal_of_id"],
            [
                "accounting_journals.tenant_id",
                "accounting_journals.company_id",
                "accounting_journals.id",
            ],
            name="fk_accounting_journals_reversal_of_id",
            ondelete="RESTRICT",
        ),
        Index(
            "uq_accounting_journals_number",
            "tenant_id",
            "company_id",
            "number",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        # Satu kejadian dokumen asal paling banyak satu jurnal, termasuk yang masih draft.
        Index(
            "uq_accounting_journals_source",
            "tenant_id",
            "company_id",
            "source_type",
            "source_id",
            "source_event",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "uq_accounting_journals_reversal_of",
            "tenant_id",
            "reversal_of_id",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index("ix_accounting_journals_reversal_of_id", "tenant_id", "company_id", "reversal_of_id"),
        Index("ix_accounting_journals_entry_date", "tenant_id", "company_id", "entry_date"),
        Index("ix_accounting_journals_status", "tenant_id", "company_id", "status", "entry_date"),
        Index("ix_accounting_journals_source_type", "tenant_id", "source_type"),
        CheckConstraint("status IN ('draft', 'posted')", name="status"),
        CheckConstraint(
            "(status = 'posted' AND number IS NOT NULL AND posted_at IS NOT NULL "
            "AND deleted_at IS NULL) OR (status <> 'posted' AND number IS NULL "
            "AND posted_at IS NULL AND posted_by IS NULL)",
            name="posted_fields",
        ),
        CheckConstraint(
            "num_nulls(source_type, source_id, source_event) IN (0, 3)", name="source_complete"
        ),
        CheckConstraint("reversal_of_id <> id", name="not_own_reversal"),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    number: Mapped[str | None] = mapped_column(String(64))
    entry_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), server_default=text("'draft'"))
    memo: Mapped[str | None] = mapped_column(Text)
    # Dokumen asal: jenis dan id saja, tanpa FK (ADR 0023 §1). Ketiganya kosong = jurnal manual.
    source_type: Mapped[str | None] = mapped_column(String(64))
    source_id: Mapped[UUID | None] = mapped_column(Uuid)
    source_event: Mapped[str | None] = mapped_column(String(64))
    reversal_of_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    posted_by: Mapped[UUID | None] = mapped_column(Uuid)


class JournalLine(BaseRecord, Base):
    """Satu sisi jurnal dalam mata uang fungsional. Terkunci bersama jurnalnya, dan tidak bisa
    pindah ke jurnal lain. Ke perusahaan cukup lewat FK jurnalnya, yang memuat `company_id`."""

    __tablename__ = "accounting_journal_lines"
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "journal_id"],
            [
                "accounting_journals.tenant_id",
                "accounting_journals.company_id",
                "accounting_journals.id",
            ],
            name="fk_accounting_journal_lines_journal_id",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "account_id"],
            [
                "accounting_accounts.tenant_id",
                "accounting_accounts.company_id",
                "accounting_accounts.id",
            ],
            name="fk_accounting_journal_lines_account_id",
            ondelete="RESTRICT",
        ),
        Index("ix_accounting_journal_lines_journal_id", "tenant_id", "journal_id", "position"),
        # Saldo per akun: `journal_id` untuk menggabungkan tanggal dan status jurnalnya.
        Index(
            "ix_accounting_journal_lines_account_id",
            "tenant_id",
            "company_id",
            "account_id",
            "journal_id",
        ),
        # NaN lebih besar dari semua angka dan sama dengan dirinya, jadi perlu ditolak sendiri.
        CheckConstraint(
            "debit >= 0 AND credit >= 0 AND (debit > 0) <> (credit > 0) "
            "AND debit <> 'NaN'::numeric AND credit <> 'NaN'::numeric",
            name="one_side",
        ),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    journal_id: Mapped[UUID] = tenant_fk_column()
    position: Mapped[int] = mapped_column(Integer)
    account_id: Mapped[UUID] = tenant_fk_column()
    debit: Mapped[Decimal] = mapped_column(Numeric(20, 4), server_default=text("0"))
    credit: Mapped[Decimal] = mapped_column(Numeric(20, 4), server_default=text("0"))
    description: Mapped[str | None] = mapped_column(Text)


class AccountRole(BaseRecord, Base):
    """Akun yang dipakai untuk sebuah peran (mis. `receivable`) di satu perusahaan (ACC-03)."""

    __tablename__ = "accounting_account_roles"
    __scope_columns__: ClassVar[dict[str, str]] = {"company": "company_id"}
    __table_args__ = (
        # Pengaturan: ikut hilang saat perusahaan atau akunnya dihapus permanen (ADR 0013 §5).
        # Selama masih dipetakan, akunnya tidak bisa dihapus (AccountService).
        tenant_fk("companies", "company_id", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["tenant_id", "company_id", "account_id"],
            [
                "accounting_accounts.tenant_id",
                "accounting_accounts.company_id",
                "accounting_accounts.id",
            ],
            name="fk_accounting_account_roles_account_id",
            ondelete="CASCADE",
        ),
        Index(
            "uq_accounting_account_roles_role",
            "tenant_id",
            "company_id",
            "role",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index("ix_accounting_account_roles_account_id", "tenant_id", "company_id", "account_id"),
        CheckConstraint("role ~ '^[a-z][a-z0-9_]*$'", name="role"),
    )

    company_id: Mapped[UUID] = tenant_fk_column()
    role: Mapped[str] = mapped_column(String(64))
    account_id: Mapped[UUID] = tenant_fk_column()
