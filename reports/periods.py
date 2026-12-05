"""Report periods: whole Africa/Accra days, `date_from` to `date_to` inclusive (UTC stored, Accra shown)."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from config.errors import ApiError

ACCRA = ZoneInfo("Africa/Accra")
MAX_DAYS = 366  # one year per report; a longer range is split by the caller


def day_start(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=ACCRA)


def window(date_from: date, date_to: date) -> tuple[datetime, datetime]:
    """[start, end) in Accra time. Refuses a reversed or oversized range with the field named."""
    if date_to < date_from:
        raise ApiError(400, "validation_error", "date_to must not be before date_from.", "date_to")
    if (date_to - date_from).days + 1 > MAX_DAYS:
        raise ApiError(400, "validation_error", f"A report covers at most {MAX_DAYS} days.", "date_to")
    return day_start(date_from), day_start(date_to + timedelta(days=1))
