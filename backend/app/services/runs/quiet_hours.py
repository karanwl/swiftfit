

from __future__ import annotations

import logging
from datetime import datetime, time, timezone

from app.core.config import get_settings
from app.services.runs.schedule_timing import resolve_timezone

logger = logging.getLogger(__name__)


def _parse(value: str) -> time | None:

    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        hour, _, minute = raw.partition(":")
        return time(hour=int(hour), minute=int(minute or 0))
    except (TypeError, ValueError):
        logger.warning("quiet_hours.unparseable value=%r — treating as disabled", raw)
        return None


def window() -> tuple[time, time] | None:

    settings = get_settings()
    start = _parse(getattr(settings, "quiet_hours_start", ""))
    end = _parse(getattr(settings, "quiet_hours_end", ""))
    if start is None or end is None or start == end:
        return None
    return start, end


def is_quiet(now: datetime | None = None) -> bool:

    span = window()
    if span is None:
        return False
    start, end = span

    zone = resolve_timezone(getattr(get_settings(), "quiet_hours_tz", "")) or timezone.utc
    moment = (now or datetime.now(timezone.utc)).astimezone(zone).time()

    if start < end:
        return start <= moment < end
    return moment >= start or moment < end
