"""(pyfect) ``date_time.end_of(dt, "day")`` stays on ``dt``'s day across every
time zone transition, including the historical ones whose gap or fold
touches the end of a day (Toronto's and St. John's 1919 changes at 23:30 and
23:00, Havana's midnight changes, Apia's skipped day).

Effect's ports check a handful of such days; this sweeps each transition day
of these zones from 1900 to 2040, so a resolution that lands past a gap (on
the next day) or before a fold fails here whatever the zone."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from pyfect import date_time

ZONES = (
    "America/Toronto",
    "America/St_Johns",
    "America/Havana",
    "America/Santiago",
    "America/Sao_Paulo",
    "Asia/Tehran",
    "Australia/Lord_Howe",
    "Europe/London",
    "Pacific/Apia",
)


def _transition_days(zone: ZoneInfo) -> list[date]:
    """The local days on which ``zone``'s UTC offset changes."""
    days: list[date] = []
    instant = datetime(1900, 1, 1, 12, tzinfo=UTC)
    offset = instant.astimezone(zone).utcoffset()
    while instant.year < 2040:
        following = instant + timedelta(days=1)
        next_offset = following.astimezone(zone).utcoffset()
        if next_offset != offset:
            days.append(following.astimezone(zone).date())
            days.append(instant.astimezone(zone).date())
        instant, offset = following, next_offset
    return sorted(set(days))


@pytest.mark.parametrize("zone_id", ZONES)
def test_end_of_day_stays_on_the_day_across_transitions(zone_id: str):
    zone = ZoneInfo(zone_id)
    days = _transition_days(zone)
    assert days
    wrong: list[tuple[str, str]] = []
    for day in days:
        for hour in (0, 12, 23):
            dt = date_time.make_zoned(datetime(day.year, day.month, day.day, hour), zone)
            if dt.date() != day:
                continue  # the hour falls in a gap that crosses midnight
            end = date_time.end_of(dt, "day")
            after = (end.astimezone(UTC) + timedelta(milliseconds=1)).astimezone(zone)
            if not (end >= dt and end.date() == day and after.date() > day):
                wrong.append((dt.isoformat(), end.isoformat()))
    assert wrong == []
