"""Jam tenang (CORE-NTF-04): perhitungan murni, tanpa I/O.

Jendela `[start, end)` dalam waktu lokal zona user; boleh melewati tengah malam (start > end,
mis. 22:00-07:00). `start == end` = tidak ada jendela. Mengembalikan instan UTC akhir jendela.
"""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Zona waktu bawaan bila user belum menyetelnya (belum ada kolom timezone di tabel users).
DEFAULT_TIMEZONE = "Asia/Jakarta"


def quiet_hours_end(
    now: datetime, start: time | None, end: time | None, tz: str
) -> datetime | None:
    """Akhir jam tenang (UTC) bila `now` berada di dalamnya; selain itu None."""
    if start is None or end is None or start == end:
        return None
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, OSError):  # data DB rusak: jangan gagalkan notify
        zone = ZoneInfo(DEFAULT_TIMEZONE)
    local = now.astimezone(zone)
    t = local.time().replace(tzinfo=None)
    if start < end:
        inside = start <= t < end
        end_date = local.date()
    else:  # melewati tengah malam
        inside = t >= start or t < end
        end_date = local.date() + timedelta(days=1) if t >= start else local.date()
    if not inside:
        return None
    # Susun waktu lokal akhir jendela; zoneinfo menangani lipatan/celah DST.
    end_local = datetime.combine(end_date, end, tzinfo=zone)
    end_utc = end_local.astimezone(UTC)
    return end_utc if end_utc > now else now
