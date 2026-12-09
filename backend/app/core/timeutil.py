"""Practice-local dates. Appointments are stored in UTC and shown in the practice's timezone."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.core.config import get_settings


def tz() -> ZoneInfo:
    return ZoneInfo(get_settings().timezone)


def today_local() -> date:
    return datetime.now(tz()).date()


def local_date(dt: datetime) -> date:
    return dt.astimezone(tz()).date()


def local_dt(dt: datetime) -> datetime:
    return dt.astimezone(tz())


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=tz())
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)
