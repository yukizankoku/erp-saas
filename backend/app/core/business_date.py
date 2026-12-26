"""Tanggal bisnis: instan UTC → tanggal kalender pada zona waktu branch/company (PRD §7.16)."""

from datetime import date, datetime
from zoneinfo import ZoneInfo


def business_date(utc_dt: datetime, tz_name: str) -> date:
    """Tanggal lokal dari `utc_dt` (wajib aware; naive ditolak) pada zona IANA `tz_name`."""
    if utc_dt.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    return utc_dt.astimezone(ZoneInfo(tz_name)).date()


def resolve_timezone(branch_tz: str | None, company_tz: str) -> str:
    """Zona efektif: branch bila diisi, selain itu company (NULL → ikut company)."""
    return branch_tz or company_tz
