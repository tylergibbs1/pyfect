"""Calendar arithmetic on aware datetimes, as Effect's ``DateTime.add`` /
``startOf`` / ``endOf`` / ``nearest``.

Time units (hours and smaller) move the instant: ``add(dt, hours=24)`` is
always 24 elapsed hours. Calendar units (days and larger) move the
wall-clock time in ``dt``'s zone, then resolve it with
``make_zoned(..., disambiguation="compatible")``. Plain ``dt +
timedelta(hours=1)`` on a ``ZoneInfo`` datetime moves the wall clock
instead, which is wrong for elapsed time across a DST change."""

from __future__ import annotations

import calendar
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal
from typing import Literal

from pyfect.date_time._epoch import (
    from_epoch_micros,
    from_epoch_millis,
    to_epoch_micros,
    to_epoch_millis,
)
from pyfect.date_time._zones import make_zoned, zone_of

type _DayUnit = Literal["day", "week", "month", "year"]
type Unit = Literal["millisecond", "second", "minute", "hour"] | _DayUnit


def add(
    dt: datetime,
    *,
    years: int = 0,
    months: int = 0,
    weeks: int = 0,
    days: int = 0,
    hours: float = 0,
    minutes: float = 0,
    seconds: float = 0,
    milliseconds: float = 0,
    microseconds: float = 0,
) -> datetime:
    """``dt`` moved by the given units, keeping its zone. The order of the
    arguments does not matter. The time units are added first, one at a time
    from the smallest, each sum cut to a whole millisecond toward the epoch
    (Effect's ``setTime``). Then years and months together, which clamp once
    to the last day of the month (Jan 31 + 1 month = Feb 28/29), then weeks
    and days."""
    zone = zone_of(dt, "dt")
    epoch_millis = Decimal(to_epoch_micros(dt)) / 1_000
    for amount, millis_per_unit in (
        (microseconds, Decimal("0.001")),
        (milliseconds, Decimal(1)),
        (seconds, Decimal(1_000)),
        (minutes, Decimal(60_000)),
        (hours, Decimal(3_600_000)),
    ):
        if amount:
            epoch_millis = _add_truncated(epoch_millis, amount, millis_per_unit)
    # Whole microseconds (whole milliseconds once a unit is added): exact, where a float of
    # a far year's milliseconds holds only about a microsecond.
    shifted = from_epoch_micros(int(epoch_millis * 1_000)).astimezone(zone)
    if not (days or weeks or months or years):
        return shifted

    def move(wall: datetime) -> datetime:
        if years or months:
            wall = _with_month(wall, (wall.year + years) * 12 + wall.month - 1 + months)
        return wall + timedelta(days=days + 7 * weeks)

    return _on_wall_clock(shifted, zone, move)


def subtract(
    dt: datetime,
    *,
    years: int = 0,
    months: int = 0,
    weeks: int = 0,
    days: int = 0,
    hours: float = 0,
    minutes: float = 0,
    seconds: float = 0,
    milliseconds: float = 0,
    microseconds: float = 0,
) -> datetime:
    """``add`` with every unit negated."""
    return add(
        dt,
        years=-years,
        months=-months,
        weeks=-weeks,
        days=-days,
        hours=-hours,
        minutes=-minutes,
        seconds=-seconds,
        milliseconds=-milliseconds,
        microseconds=-microseconds,
    )


def start_of(
    dt: datetime, unit: Unit, *, week_starts_on: calendar.Day = calendar.SUNDAY
) -> datetime:
    """The first millisecond of ``dt``'s ``unit``, on its wall clock."""
    return _rounding(dt, unit, lambda wall: _start(wall, unit, week_starts_on))


def end_of(dt: datetime, unit: Unit, *, week_starts_on: calendar.Day = calendar.SUNDAY) -> datetime:
    """The last millisecond of ``dt``'s ``unit``, on its wall clock
    (``.999``): the latest instant whose wall-clock time is at most that.
    A wall time a DST fold repeats ends at its later occurrence, and one a
    gap skips at the last millisecond before the gap."""
    return _rounding(dt, unit, lambda wall: _end(wall, unit, week_starts_on), _latest_at_or_before)


def nearest(
    dt: datetime, unit: Unit, *, week_starts_on: calendar.Day = calendar.SUNDAY
) -> datetime:
    """The start of ``dt``'s ``unit`` or of the next one, whichever is
    closer on the wall clock; halfway rounds up."""

    def round_wall(wall: datetime) -> datetime:
        start = _start(wall, unit, week_starts_on)
        after = _end(wall, unit, week_starts_on) + timedelta(milliseconds=1)
        return start if wall - start < after - wall else after

    return _rounding(dt, unit, round_wall)


def _add_truncated(epoch_millis: Decimal, amount: float, millis_per_unit: Decimal) -> Decimal:
    """``epoch_millis`` plus ``amount`` units, cut toward zero as
    JavaScript's TimeClip cuts a time value. The float is read as the
    decimal that prints it, so ``1.001`` seconds is 1,001ms."""
    return Decimal(int(epoch_millis + Decimal(repr(amount)) * millis_per_unit))


def _rounding(
    dt: datetime,
    unit: Unit,
    f: Callable[[datetime], datetime],
    resolve: Callable[[datetime, tzinfo], datetime] = make_zoned,
) -> datetime:
    """``f`` on ``dt``'s wall clock (Effect 4.2.1's ``mutateRounding``).
    Below a day the result keeps ``dt``'s offset when the zone still has it
    there, so rounding stays in the same occurrence of a repeated hour;
    otherwise ``resolve`` turns the wall time into an instant."""
    zone = zone_of(dt, "dt")
    wall = f(dt.replace(tzinfo=None, fold=0))
    offset = dt.utcoffset()
    if unit in ("millisecond", "second", "minute", "hour") and offset is not None:
        kept = (wall - offset).replace(tzinfo=UTC).astimezone(zone)
        if kept.utcoffset() == offset:
            return kept
    return resolve(wall, zone)


def _latest_at_or_before(wall: datetime, zone: tzinfo) -> datetime:
    """The latest millisecond whose wall-clock time in ``zone`` is at most
    ``wall`` (Effect's ``"endOf"`` disambiguation): the later occurrence of
    a repeated wall time, or the last millisecond before a gap that skips
    it."""
    before_gap = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
    after_gap = wall.replace(tzinfo=zone, fold=1).astimezone(UTC)
    if before_gap.astimezone(zone).replace(tzinfo=None) == wall:
        return max(before_gap, after_gap).astimezone(zone)
    # In a gap the after-gap offset gives the earlier instant, whose wall time
    # is before ``wall``, and the before-gap offset the later one, after it.
    low, high = to_epoch_millis(after_gap), to_epoch_millis(before_gap)
    while low + 1 < high:
        middle = (low + high) // 2
        if from_epoch_millis(middle).astimezone(zone).replace(tzinfo=None) <= wall:
            low = middle
        else:
            high = middle
    return from_epoch_millis(low).astimezone(zone)


def _on_wall_clock(dt: datetime, zone: tzinfo, f: Callable[[datetime], datetime]) -> datetime:
    """Apply ``f`` to ``dt``'s naive wall-clock time and resolve the result
    in ``zone``."""
    return make_zoned(f(dt.replace(tzinfo=None, fold=0)), zone)


def _with_month(wall: datetime, month_index: int) -> datetime:
    """``wall`` in month ``month_index`` (years * 12 + zero-based month),
    with the day clamped to that month's length."""
    year, month0 = divmod(month_index, 12)
    last_day = calendar.monthrange(year, month0 + 1)[1]
    return wall.replace(year=year, month=month0 + 1, day=min(wall.day, last_day))


def _days_into_week(wall: datetime, week_starts_on: calendar.Day) -> int:
    return (wall.weekday() - week_starts_on) % 7


def _start(wall: datetime, unit: Unit, week_starts_on: calendar.Day) -> datetime:
    match unit:
        case "millisecond":
            return wall.replace(microsecond=wall.microsecond // 1_000 * 1_000)
        case "second":
            return wall.replace(microsecond=0)
        case "minute":
            return wall.replace(second=0, microsecond=0)
        case "hour":
            return wall.replace(minute=0, second=0, microsecond=0)
        case "day" | "week" | "month" | "year":
            return _start_of_days(_midnight(wall), unit, week_starts_on)


def _start_of_days(midnight: datetime, unit: _DayUnit, week_starts_on: calendar.Day) -> datetime:
    match unit:
        case "day":
            return midnight
        case "week":
            return midnight - timedelta(days=_days_into_week(midnight, week_starts_on))
        case "month":
            return midnight.replace(day=1)
        case "year":
            return midnight.replace(month=1, day=1)


def _end(wall: datetime, unit: Unit, week_starts_on: calendar.Day) -> datetime:
    match unit:
        case "millisecond":
            return wall.replace(microsecond=wall.microsecond // 1_000 * 1_000)
        case "second":
            return wall.replace(microsecond=999_000)
        case "minute":
            return wall.replace(second=59, microsecond=999_000)
        case "hour":
            return wall.replace(minute=59, second=59, microsecond=999_000)
        case "day" | "week" | "month" | "year":
            return _end_of_days(_last_moment(wall), unit, week_starts_on)


def _end_of_days(last: datetime, unit: _DayUnit, week_starts_on: calendar.Day) -> datetime:
    match unit:
        case "day":
            return last
        case "week":
            return last + timedelta(days=6 - _days_into_week(last, week_starts_on))
        case "month":
            return last.replace(day=calendar.monthrange(last.year, last.month)[1])
        case "year":
            return last.replace(month=12, day=31)


def _midnight(wall: datetime) -> datetime:
    return wall.replace(hour=0, minute=0, second=0, microsecond=0)


def _last_moment(wall: datetime) -> datetime:
    return wall.replace(hour=23, minute=59, second=59, microsecond=999_000)
