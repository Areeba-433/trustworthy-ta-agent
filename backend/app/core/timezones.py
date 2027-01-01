"""Time-zone helpers: the database keeps UTC; people see APP_TIMEZONE (Asia/Karachi)."""

import logging
from datetime import datetime, timezone, tzinfo

from app.core.config import settings

logger = logging.getLogger(__name__)


def local_zone() -> tzinfo:
    """APP_TIMEZONE as a tzinfo; UTC if the name is unknown (or tzdata is missing on Windows)."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(settings.APP_TIMEZONE)
    except Exception:
        logger.warning("unknown APP_TIMEZONE %r, using UTC", settings.APP_TIMEZONE)
        return timezone.utc


def as_utc(value: datetime, naive_is_local: bool = False) -> datetime:
    """An aware UTC datetime. A naive one is read as APP_TIMEZONE if naive_is_local,
    otherwise as UTC (sqlite gives naive values back)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=local_zone() if naive_is_local else timezone.utc)
    return value.astimezone(timezone.utc)


def local_text(value: datetime) -> str:
    """"Sat 02 Jan 2027, 09:00 AM (PKT)" in APP_TIMEZONE, for emails."""
    local = as_utc(value).astimezone(local_zone())
    return f"{local:%a %d %b %Y, %I:%M %p} ({local.tzname()})"
