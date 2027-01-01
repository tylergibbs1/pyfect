"""Matching a datetime against a ``Cron`` and searching for the next or
previous matching instant, following Effect's ``Cron.next`` / ``prev``
field by field (and its DST handling) on a wall-clock time in the cron's
zone."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, tzinfo

from pyfect.cron._model import Cron
from pyfect.cron._wall import days_in_month, weekday, with_fields
from pyfect.date_time._zones import zone_local, zone_of

_SEARCH_BUDGET = 10_000
_SECOND = timedelta(seconds=1)
_DAY = timedelta(days=1)


def match(cron: Cron, date: datetime) -> bool:
    """Whether ``date`` (an aware datetime), read in the cron's zone, is one
    of the cron's times."""
    zone_of(date, "date")
    wall = (date if cron.tz is None else date.astimezone(cron.tz)).replace(tzinfo=None)
    fields = (
        (cron.seconds, wall.second),
        (cron.minutes, wall.minute),
        (cron.hours, wall.hour),
        (cron.months, wall.month),
    )
    return all(not allowed or value in allowed for allowed, value in fields) and _day_matches(
        cron, wall
    )


def _day_matches(cron: Cron, wall: datetime) -> bool:
    """Days and weekdays both restricted match either, unless ``and_``."""
    in_days = wall.day in cron.days
    in_weekdays = weekday(wall) in cron.weekdays
    if cron.and_ or not cron.days or not cron.weekdays:
        return (not cron.days or in_days) and (not cron.weekdays or in_weekdays)
    return in_days or in_weekdays


def next(cron: Cron, now: datetime | None = None) -> datetime:
    """The first of the cron's times strictly after ``now`` (default: the
    current time), in the cron's zone. A wall time a DST fold repeats runs
    at the occurrence ``cron.on_dst_overlap`` picks (both with ``"both"``);
    one a DST gap skips runs later by the length of the gap (02:30 at 03:30
    when clocks move from 02:00 to 03:00). Raises ``ValueError`` when no time
    matches (such as February 30)."""
    return _step(cron, now, reverse=False)


def prev(cron: Cron, now: datetime | None = None) -> datetime:
    """The last of the cron's times strictly before ``now`` (default: the
    current time), in the cron's zone. Raises ``ValueError`` when no time
    matches."""
    return _step(cron, now, reverse=True)


def _step(cron: Cron, now: datetime | None, *, reverse: bool) -> datetime:
    start = _start(cron, now)
    zone = zone_of(start, "now")
    instant = start.astimezone(UTC)
    try:
        return _Search(cron, zone, reverse=reverse).run(instant).astimezone(zone)
    except (OverflowError, ValueError):
        # Running off ``datetime``'s years 1-9999 means nothing matched.
        raise _NoMatch from None


def sequence(cron: Cron, now: datetime | None = None) -> Iterator[datetime]:
    """The cron's times after ``now`` (default: the current time), forever."""
    current = now
    while True:
        current = next(cron, current)
        yield current


def _start(cron: Cron, now: datetime | None) -> datetime:
    """``now`` in the zone the search runs in: the cron's, else ``now``'s
    own, else the system's, whose offset follows its DST changes."""
    if now is None:
        now = datetime.now(UTC).astimezone(zone_local())
    zone_of(now, "now")
    return now if cron.tz is None else now.astimezone(cron.tz)


class _NoMatch(ValueError):
    def __init__(self) -> None:
        super().__init__("Unable to find cron date")


class _Search:
    """One ``next`` or ``prev``. Instants are UTC datetimes; a wall time is
    an instant plus an offset, and only ``_Walk`` reads its fields."""

    def __init__(self, cron: Cron, zone: tzinfo, *, reverse: bool) -> None:
        self.policy = cron.on_dst_overlap
        self.zone = zone
        self.reverse = reverse
        self.walk = _Walk(cron, reverse=reverse)

    def run(self, now: datetime) -> datetime:
        # The nearest whole second strictly past the input. Going backward, a
        # fractional input already has one.
        start = now.replace(microsecond=0)
        if not self.reverse:
            start += _SECOND
        elif now.microsecond == 0:
            start -= _SECOND
        before, after = self._offsets_around(start)
        if before == after:
            found, offset = self._scan(start, before), before
        else:
            change = self._change_near(start, before)
            found, offset = self._scan_change(start, change, before, after)
            if abs(found - change) <= _DAY:
                return found
        # The offset can change again on the way to ``found``. That doesn't
        # affect which wall time matches, except around a change next to it.
        before, after = self._offsets_around(found)
        if before == after:
            return found + offset - before
        near = min(start, found + _DAY) if self.reverse else max(start, found - _DAY)
        return self._scan_change(near, self._change_near(found, before), before, after)[0]

    def _scan(self, start: datetime, offset: timedelta) -> datetime:
        """The nearest time from ``start`` on, as if ``offset`` always applied."""
        wall = self.walk.run((start + offset).replace(tzinfo=None))
        return wall.replace(tzinfo=UTC) - offset

    def _scan_change(
        self, start: datetime, change: datetime, before: timedelta, after: timedelta
    ) -> tuple[datetime, timedelta]:
        """The nearest time from ``start`` on, and its offset, around the
        instant the offset changes. Under one offset wall-clock order is
        instant order, so this searches under each, limited to the instants
        where its wall times count: in a gap, skipped wall times keep the old
        offset for one gap length; in a fold, the policy can drop one of the
        two occurrences."""
        repeated = before - after
        fold = repeated > timedelta(0)
        old_end = change if fold and self.policy != "later" else change - repeated
        new_start = change + repeated if fold and self.policy == "earlier" else change
        if self.reverse:
            old = self._scan(min(start, old_end - _SECOND), before)
            new = self._scan(start, after)
            use_old = new < new_start or old > new
        else:
            old = self._scan(start, before)
            new = self._scan(max(start, new_start), after)
            use_old = old < old_end and old < new
        return (old, before) if use_old else (new, after)

    def _change_near(self, instant: datetime, before: timedelta) -> datetime:
        """The first second the offset is no longer ``before``, which it was a
        day before ``instant`` and is not a day after it."""
        low, high = instant - _DAY, instant + _DAY
        while high - low > _SECOND:
            middle = low + (high - low) // _SECOND // 2 * _SECOND
            if _utc_offset(middle, self.zone) == before:
                low = middle
            else:
                high = middle
        return high

    def _offsets_around(self, instant: datetime) -> tuple[timedelta, timedelta]:
        """The offsets a day before and a day after ``instant``, taken to have
        at most one change between them, as ``make_zoned`` does."""
        return self._offset(instant, -_DAY), self._offset(instant, _DAY)

    def _offset(self, instant: datetime, shift: timedelta) -> timedelta:
        try:
            return _utc_offset(instant + shift, self.zone)
        except OverflowError:  # ``instant`` is on the first or last day there is
            return _utc_offset(instant, self.zone)


type _Step = Callable[[datetime], datetime | None]


class _Walk:
    """Finds the nearest matching wall time. Each field step either moves the
    wall time (to the field's nearest allowed value, resetting the smaller
    fields to their boundary) or accepts it; the search ends when every field
    accepts."""

    def __init__(self, cron: Cron, *, reverse: bool) -> None:
        plan = cron._plan
        self.cron = cron
        self.reverse = reverse
        self.tick = -1 if reverse else 1
        self.table = plan.prev if reverse else plan.next
        self.bound = plan.last if reverse else plan.first

    def run(self, wall: datetime) -> datetime:
        """The first match from ``wall`` (a whole second, itself included) on."""
        steps: tuple[_Step, ...] = (self._second, self._minute, self._hour, self._day, self._month)
        for _ in range(_SEARCH_BUDGET):
            moved = _first_move(steps, wall)
            if moved is None:
                return wall
            wall = moved
        raise _NoMatch

    def _needs_step(self, target: int, current: int) -> bool:
        return target < current if self.reverse else target > current

    def _day_start(self, wall: datetime, *, day: int) -> datetime:
        b = self.bound
        return with_fields(wall, day=day, hour=b.hour, minute=b.minute, second=b.second)

    def _second(self, wall: datetime) -> datetime | None:
        if not self.cron.seconds:
            return None
        target = self.table.second[wall.second]
        if target is None:
            return with_fields(wall, minute=wall.minute + self.tick, second=self.bound.second)
        return with_fields(wall, second=target) if self._needs_step(target, wall.second) else None

    def _minute(self, wall: datetime) -> datetime | None:
        if not self.cron.minutes:
            return None
        b = self.bound
        target = self.table.minute[wall.minute]
        if target is None:
            return with_fields(wall, hour=wall.hour + self.tick, minute=b.minute, second=b.second)
        if self._needs_step(target, wall.minute):
            return with_fields(wall, minute=target, second=b.second)
        return None

    def _hour(self, wall: datetime) -> datetime | None:
        if not self.cron.hours:
            return None
        b = self.bound
        target = self.table.hour[wall.hour]
        if target is None:
            return self._day_start(wall, day=wall.day + self.tick)
        if self._needs_step(target, wall.hour):
            return with_fields(wall, hour=target, minute=b.minute, second=b.second)
        return None

    def _day(self, wall: datetime) -> datetime | None:
        cron = self.cron
        if not cron.weekdays and not cron.days:
            return None
        if cron.and_:
            day_ok = not cron.days or wall.day in cron.days
            weekday_ok = not cron.weekdays or weekday(wall) in cron.weekdays
            return (
                None if day_ok and weekday_ok else self._day_start(wall, day=wall.day + self.tick)
            )
        add_days = self._days_to_candidate(wall)
        return None if add_days == 0 else self._day_start(wall, day=wall.day + add_days)

    def _days_to_candidate(self, wall: datetime) -> int:
        """Days to the nearest day matching the day-of-month or the weekday
        restriction (whichever comes first), 0 if ``wall``'s day does."""
        by_weekday = by_day = -math.inf if self.reverse else math.inf
        if self.cron.weekdays:
            by_weekday = self._days_by_weekday(wall)
        if self.cron.days and by_weekday != 0:
            by_day = self._days_by_day(wall)
        return int(max(by_weekday, by_day) if self.reverse else min(by_weekday, by_day))

    def _days_by_weekday(self, wall: datetime) -> int:
        current = weekday(wall)
        target = self.table.weekday[current]
        if target is not None:
            return target - current
        if self.reverse:
            return self.bound.weekday - 7 - current
        return 7 - current + self.bound.weekday

    def _days_by_day(self, wall: datetime) -> int:
        current = wall.day
        target = self.table.day[current]
        month_days = days_in_month(wall.year, wall.month)
        if target is None and self.reverse:
            # Day zero is the previous month's last day. These two probes
            # cover every valid day of the month.
            previous = with_fields(wall, day=0)
            found = self.table.day[previous.day]
            if found is None:
                previous = with_fields(previous, day=0)
                found = self.table.day[previous.day]
            if found is None:
                raise _NoMatch
            return (with_fields(previous, day=found) - wall).days
        if target is None or (not self.reverse and target > month_days):
            # A next matching day missing from this month must not overflow
            # past the earlier matching days of the next one.
            return month_days - current + self.bound.day
        return target - current

    def _month(self, wall: datetime) -> datetime | None:
        if not self.cron.months:
            return None
        b = self.bound
        target = self.table.month[wall.month]
        if target is None:
            wall = with_fields(wall, year=wall.year + self.tick)
            target = b.month
        elif not self._needs_step(target, wall.month):
            return None
        wall = with_fields(wall, month=target, day=self._month_start_day(wall.year, target))
        return with_fields(wall, hour=b.hour, minute=b.minute, second=b.second)

    def _month_start_day(self, year: int, month: int) -> int:
        last_day = days_in_month(year, month)
        if self.cron.days and not self.cron.weekdays:
            if not self.reverse:
                return self.bound.day
            found = self.table.day[last_day]
            return last_day if found is None else found
        return last_day if self.reverse else 1


def _utc_offset(instant: datetime, zone: tzinfo) -> timedelta:
    offset = instant.astimezone(zone).utcoffset()
    assert offset is not None
    return offset


def _first_move(steps: tuple[_Step, ...], wall: datetime) -> datetime | None:
    for step in steps:
        moved = step(wall)
        if moved is not None:
            return moved
    return None
