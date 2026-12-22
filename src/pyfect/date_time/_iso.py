"""RFC 9557 strings (``2024-07-21T20:12:34+12:00[Pacific/Auckland]``):
ISO 8601 plus the zone's name, which ``isoformat`` leaves out. The ISO
part is read as JavaScript's ``Date`` reads it (``_js_date``)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from pyfect import _js_date as js_date
from pyfect._js import to_iso_string
from pyfect.date_time._zones import parse_offset, zone_from_string, zone_of, zone_offset

_ZONED = re.compile(r"^(.{17,35})\[(.+)\]$")

_LAST_OFFSET_WITH_SECONDS = datetime(1973, 1, 1, tzinfo=UTC)
"""No IANA zone has one since Africa/Monrovia left -00:44:30 on 1972-01-07."""


def format_iso(dt: datetime) -> str:
    """``dt`` in UTC to the millisecond, as JavaScript's ``toISOString``
    (Effect's ``DateTime.formatIso``): ``2024-01-01T00:00:00.000Z``."""
    return to_iso_string(dt)


def utc_to_string(dt: datetime) -> str:
    """A ``DateTime.Utc`` as JavaScript's ``String(...)`` writes it:
    ``DateTime.Utc(2024-01-01T00:00:00.000Z)``."""
    return f"DateTime.Utc({format_iso(dt)})"


def zone_to_string(zone: tzinfo) -> str:
    """A named zone's IANA key, else its offset as ``+03:00`` (Effect's
    ``DateTime.zoneToString``)."""
    if isinstance(zone, ZoneInfo):
        return zone.key
    offset = zone.utcoffset(None)
    if offset is None:
        return str(zone)
    sign = "-" if offset.total_seconds() < 0 else "+"
    minutes = abs(int(offset.total_seconds())) // 60
    return f"{sign}{minutes // 60:02d}:{minutes % 60:02d}"


def format_iso_zoned(dt: datetime) -> str:
    """Effect's ``DateTime.formatIsoZoned``: ``dt``'s wall clock to the
    millisecond, its offset to the minute (``+05:30``), then ``[zone]``
    when the zone is a named ``ZoneInfo``:
    ``2024-07-21T20:12:34.000+12:00[Pacific/Auckland]``."""
    zone = zone_of(dt, "dt")
    offset = dt.utcoffset() or timedelta(0)
    wall = dt.replace(tzinfo=None).isoformat(timespec="milliseconds")
    text = wall + _offset_text(offset)
    return f"{text}[{zone.key}]" if isinstance(zone, ZoneInfo) else text


def _offset_text(offset: timedelta) -> str:
    # Effect's ``offsetToString``: whole minutes, rounded half up.
    millis = offset // timedelta(milliseconds=1)
    hours, rest = divmod(abs(millis), 3_600_000)
    minutes = (rest + 30_000) // 60_000
    if minutes == 60:
        hours, minutes = hours + 1, 0
    return f"{'-' if millis < 0 else '+'}{hours:02d}:{minutes:02d}"


def make_zoned_from_string(text: str) -> datetime | None:
    """Parse ``format_iso_zoned``'s output, or an ISO string ending in an
    offset (whose zone is then that fixed offset). The instant comes from
    the ISO part (UTC when it has no offset); ``None`` if either part
    does not parse, or if a ``datetime`` cannot hold it in that zone."""
    found = _ZONED.match(text)
    zone: tzinfo | None
    if found is None:
        iso = text
        offset = parse_offset(text)
        zone = None if offset is None else zone_offset(offset)
    else:
        iso, zone = found[1], zone_from_string(found[2])
    instant = js_date.to_datetime(js_date.parse_input(iso))
    if zone is None or instant is None:
        return None
    try:
        dt = instant.astimezone(zone)
    except OverflowError:
        return None
    if isinstance(zone, ZoneInfo) and instant < _LAST_OFFSET_WITH_SECONDS:
        return _at_written_offset(dt, iso)
    return dt


def _at_written_offset(literal: datetime, iso: str) -> datetime:
    """The instant ``format_iso_zoned`` wrote as ``iso``, which reads as ``literal``.

    It rounds a named zone's offset to the minute, so one with seconds (local mean time at
    +05:21:10) is written as ``+05:21``. When the zone's offset at ``literal`` is not the
    written one, look for an instant whose exact offset rounds to it, as Temporal does.
    Rounding moves the offset by at most 30 seconds: looking that far each way covers both
    sides of a transition."""
    written = parse_offset(iso)
    if written is None or literal.utcoffset() == written:
        return literal
    zone, instant = literal.tzinfo, literal.astimezone(UTC)
    for seconds in (0, -30, 30):
        try:
            offset = (instant + timedelta(seconds=seconds)).astimezone(zone).utcoffset()
            if offset is None or _offset_text(offset) != _offset_text(written):
                continue
            found = (instant + written - offset).astimezone(zone)
        except OverflowError:
            continue
        if found.utcoffset() == offset:
            return found
    return literal
