"""Activity Log timestamps and viewer-local day boundaries. No changes to stored history."""
import os
from datetime import date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo


def server_zone() -> tzinfo:
    """Zone used by the API and database's existing naive business timestamps."""
    name = os.getenv("TZ", "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except (KeyError, ValueError):
            pass
    return datetime.now().astimezone().tzinfo


def display_zone(name: str = "UTC") -> tuple[tzinfo, str]:
    """Validate the browser's IANA zone; keep its historical daylight-saving rules. Anything that isn't a zone (an
    unknown name, a folder such as "America", a data file) raises ValueError."""
    try:
        return ZoneInfo(name), name
    except (KeyError, ValueError, OSError) as err:  # ZoneInfoNotFoundError is a KeyError; folders raise OSError
        raise ValueError(f"not a time zone: {name!r}") from err


def aware(value: datetime | None) -> datetime | None:
    """Send the existing server timestamp as an unambiguous instant, at whole seconds."""
    if value is None:
        return None
    return value.replace(microsecond=0, tzinfo=server_zone())


def day_start(day: date, zone: tzinfo) -> datetime:
    """Viewer's midnight as a server-local timestamp for comparison with created_at."""
    return datetime.combine(day, time(), zone).astimezone(server_zone()).replace(tzinfo=None)


def day_range(date_from: date | None, date_to: date | None, zone: tzinfo) -> tuple[datetime | None, datetime | None]:
    """Inclusive local dates as [start, end), including 23/25-hour daylight-saving days."""
    return (day_start(date_from, zone) if date_from else None,
            day_start(date_to + timedelta(days=1), zone) if date_to else None)
