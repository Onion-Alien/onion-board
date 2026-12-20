"""Wall-clock rules for scheduled playback."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta


def clock(t) -> tuple[int, int] | None:
    """ "18:05" as (18, 5); None when it isn't a time."""
    try:
        h, m = map(int, t.split(":"))
    except (AttributeError, ValueError):
        return None
    return (h, m) if 0 <= h < 24 and 0 <= m < 60 else None


def next_time(now: datetime, days: list[int], times: list[str]) -> datetime:
    """The first of its set times after `now`."""
    for d in range(8):
        day = now + timedelta(days=d)
        if day.weekday() in days:
            for h, m in sorted(t for t in map(clock, times) if t is not None):
                at = day.replace(hour=h, minute=m, second=0, microsecond=0)
                if at > now:
                    return at
    return now + timedelta(days=7)


def in_hours(now: datetime, hours: Sequence[str]) -> bool:
    lo, hi = (clock(t) or (0, 0) for t in hours)
    t = (now.hour, now.minute)
    return lo <= t < hi if lo < hi else t >= lo or t < hi   # (or over midnight)
