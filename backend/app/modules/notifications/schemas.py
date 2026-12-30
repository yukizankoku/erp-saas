"""Schema Pydantic API notifikasi."""

import re
from datetime import datetime, time
from typing import Any, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.notifications.service import validate_timezone_name

_TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}$")


class NotificationOut(BaseModel):
    id: UUID
    event_type: str
    title: str
    body: str
    payload: dict[str, Any]
    link: str | None
    read_at: datetime | None
    created_at: datetime


class NotificationPage(BaseModel):
    items: list[NotificationOut]
    next_cursor: UUID | None


class UnreadCountOut(BaseModel):
    count: int


class MarkAllReadOut(BaseModel):
    updated: int


class PreferenceOut(BaseModel):
    event_type: str
    title: str
    in_app: bool
    email: bool


class PreferenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str = Field(min_length=1, max_length=64)
    in_app: bool
    email: bool


class PreferencesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PreferenceIn] = Field(max_length=200)


class PreferencesOut(BaseModel):
    items: list[PreferenceOut]
    email_verified: bool = Field(
        description="`false` = alamat belum terbukti; email notifikasi tidak dikirim"
    )


class QuietHoursModel(BaseModel):
    """Jam tenang waktu lokal `timezone` (IANA). `start`/`end` null bersama = tanpa jam tenang."""

    model_config = ConfigDict(extra="forbid")

    start: time | None = None
    end: time | None = None
    timezone: str = Field(default="Asia/Jakarta", max_length=64)

    @field_validator("start", "end")
    @classmethod
    def _naive_minutes(cls, value: time | None) -> time | None:
        if value is None:
            return None
        if value.tzinfo is not None:
            raise ValueError("quiet hours must be local times without UTC offset")
        return value.replace(second=0, microsecond=0)

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        if not _TZ_RE.fullmatch(value):
            raise ValueError("invalid timezone name")
        return validate_timezone_name(value)

    @model_validator(mode="after")
    def _both_or_none(self) -> Self:
        if (self.start is None) != (self.end is None):
            raise ValueError("start and end must be set together")
        return self
