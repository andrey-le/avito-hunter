#!/usr/bin/env python3
"""Centralized timezone policy for Avito Hunter.

Three kinds of time are kept apart:

* **Internal instants** (``first_seen_at``, scan times, outbox timestamps,
  ``next_run_at``) are stored in UTC and converted to ``display_timezone`` only
  for display.
* **Avito source dates** (``published_at``) are local wall-clock values without
  a timezone.  They are interpreted in ``display_timezone`` at collection time
  and keep that wall-clock value; the original text stays in
  ``published_at_text``.
* **Relative dates** ("сегодня", "3 дня назад") are resolved against the
  current date in ``display_timezone``, never against the host timezone.

The module is independent from SQLite and the Web UI: callers pass a
``ZoneInfo`` or a timezone name.  ``zoneinfo`` is the only timezone source, so
DST transitions are handled by the IANA database instead of manual offsets.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Europe/Moscow"

LOGGER = logging.getLogger("avito_time")

# A full ISO date-time; a bare date keeps its historical shape.
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")

# Invalid values are reported once per value, not on every API request.
_WARNED: set[str] = set()


def is_valid_timezone(name: Any) -> bool:
    """Return True when *name* is a valid IANA timezone key."""
    if not isinstance(name, str) or not name.strip():
        return False
    try:
        ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def warn_invalid_timezone(
    name: Any, logger: logging.Logger | None = None
) -> None:
    """Log one warning per invalid timezone value."""
    key = str(name)
    if key in _WARNED:
        return
    _WARNED.add(key)
    (logger or LOGGER).warning(
        "invalid display_timezone %r; falling back to %s",
        key,
        DEFAULT_TIMEZONE,
    )


def load_timezone(
    name: Any, logger: logging.Logger | None = None
) -> ZoneInfo:
    """Return a ``ZoneInfo`` for *name*, falling back to the default.

    A missing value silently uses the default; an invalid value is reported
    once and also uses the default.  The function never raises, so a broken
    setting can never stop the application.
    """
    candidate = str(name).strip() if isinstance(name, str) else ""
    if candidate:
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            warn_invalid_timezone(candidate, logger)
    return ZoneInfo(DEFAULT_TIMEZONE)


def now(tz: ZoneInfo) -> datetime:
    """Current time in the application timezone."""
    return datetime.now(tz)


def today(tz: ZoneInfo) -> date:
    """Current calendar date in the application timezone."""
    return datetime.now(tz).date()


def to_app_tz(value: datetime, tz: ZoneInfo) -> datetime:
    """Convert an instant to the application timezone.

    Naive values are treated as UTC, matching the database convention.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(tz)


def to_utc(value: datetime) -> datetime:
    """Convert an instant to UTC; naive values are treated as UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_iso(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp, returning ``None`` for anything else."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def shift_instant(
    value: datetime,
    *,
    minutes: int = 0,
    hours: int = 0,
    tz: ZoneInfo | None = None,
) -> datetime:
    """Shift an instant by an absolute duration.

    The arithmetic is done in UTC and converted back, so a shift across a DST
    transition never produces a nonexistent wall-clock time.
    """
    target = tz or value.tzinfo or timezone.utc
    shifted = to_utc(value) + timedelta(minutes=minutes, hours=hours)
    return shifted.astimezone(target)


def start_of_day(value: date, tz: ZoneInfo) -> datetime:
    """Return 00:00 of *value* in *tz*.

    If local midnight does not exist because of a DST transition, ``zoneinfo``
    resolves it with the offset in effect before the transition (``fold=0``).
    The result is always a valid instant.
    """
    return datetime.combine(value, time.min, tzinfo=tz)


def localize_instant(value: Any, tz: ZoneInfo) -> Any:
    """Convert an ISO instant to *tz* for display.

    Non-timestamp values are returned unchanged.  Naive timestamps are treated
    as UTC.  The result keeps an explicit offset so the API stays unambiguous.
    """
    parsed = parse_iso(value)
    if parsed is None:
        return value
    return to_app_tz(parsed, tz).isoformat(timespec="seconds")


def localize_source(value: Any, tz: ZoneInfo) -> Any:
    """Re-attach a source wall-clock value to *tz* without shifting it.

    Avito's ``published_at`` is a local date/time without a timezone.  It is
    interpreted in ``display_timezone`` at collection time, so the calendar
    date and the clock time must survive a later timezone change.  Only the
    offset is replaced; the wall-clock value is preserved.
    """
    parsed = parse_iso(value)
    if parsed is None:
        return value
    if not isinstance(value, str) or not _DATETIME_RE.match(value.strip()):
        # A bare date (historical record) keeps its shape.
        return value
    wall_clock = parsed.replace(tzinfo=None)
    return wall_clock.replace(tzinfo=tz).isoformat(timespec="seconds")


def format_datetime(
    value: Any, tz: ZoneInfo, pattern: str = "%Y-%m-%d %H:%M"
) -> str:
    """Format an instant for the user in the application timezone."""
    parsed = parse_iso(value) if isinstance(value, str) else value
    if not isinstance(parsed, datetime):
        return str(value or "")
    return to_app_tz(parsed, tz).strftime(pattern)
