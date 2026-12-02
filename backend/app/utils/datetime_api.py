"""Consistent datetime serialization for JSON APIs (JavaScript Date parsing)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional


def datetime_to_api_iso(dt: Optional[datetime]) -> Optional[str]:
    """
    Return an ISO 8601 string with explicit UTC offset.

    Naive datetimes are treated as UTC (legacy rows from datetime.utcnow()).
    Without an offset, ECMAScript parses 'YYYY-MM-DDTHH:mm:ss' as *local* time,
    which shifts wall-clock display by the user's timezone vs stored UTC.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()
