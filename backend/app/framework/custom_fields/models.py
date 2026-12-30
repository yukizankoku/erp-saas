"""Tabel `custom_field_definitions` (CORE-DYN-01, ADR 0014 §2). Konfigurasi, tanpa DDL runtime."""

from typing import Any
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Index,
    Integer,
    String,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.framework.custom_fields.field_types import FIELD_TYPES
from app.framework.record import BaseRecord, tenant_fk, tenant_fk_column

NOT_DELETED = text("deleted_at IS NULL")
FIELD_KEY_SQL = "field_key ~ '^[a-z][a-z0-9_]{0,39}$'"
FIELD_TYPE_SQL = "field_type IN (" + ", ".join(f"'{t}'" for t in FIELD_TYPES) + ")"


class CustomFieldDefinition(BaseRecord, Base):
    """`company_id` NULL = definisi tenant; terisi = override/tambahan untuk satu company."""

    __tablename__ = "custom_field_definitions"
    __table_args__ = (
        # Pengaturan: ikut hilang saat induknya dihapus permanen (ADR 0013 §5, #323).
        tenant_fk("companies", "company_id", ondelete="CASCADE"),
        # NULLS NOT DISTINCT (PG 15+): satu definisi tenant per (model, key).
        Index(
            "uq_custom_field_definitions_scope",
            "tenant_id",
            "model_key",
            "field_key",
            "company_id",
            unique=True,
            postgresql_where=NOT_DELETED,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_custom_field_definitions_tenant_id_model_key", "tenant_id", "model_key"),
        CheckConstraint(FIELD_KEY_SQL, name="field_key"),
        CheckConstraint(FIELD_TYPE_SQL, name="field_type"),
    )

    company_id: Mapped[UUID | None] = tenant_fk_column(nullable=True)
    model_key: Mapped[str] = mapped_column(String(64))
    field_key: Mapped[str] = mapped_column(String(40))
    field_type: Mapped[str] = mapped_column(String(16))
    label: Mapped[dict[str, str]] = mapped_column(JSONB)
    help_text: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    default_value: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    filterable: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Data pribadi: nilainya disamarkan di log audit yang tidak bisa dihapus (ADR 0014 §14).
    personal: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    tab: Mapped[str | None] = mapped_column(String(64))
    section: Mapped[str | None] = mapped_column(String(64))
    sort_order: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    visible_role_ids: Mapped[list[UUID] | None] = mapped_column(ARRAY(Uuid))
    editable_role_ids: Mapped[list[UUID] | None] = mapped_column(ARRAY(Uuid))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
