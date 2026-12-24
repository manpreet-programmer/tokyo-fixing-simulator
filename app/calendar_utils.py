"""Settlement calendar and Asia/Tokyo scheduling helpers.

Strategy settlement days: 5, 10, 15, 20, 25, 30 of each month.
If the nominal date is a Saturday or Sunday, the preceding Friday is used.
A nominal date that does not exist in the month (e.g. 30 February) is skipped.

All scheduling is done in Asia/Tokyo. Timestamps are stored as timezone-aware
UTC datetimes and rendered in Tokyo time for display.
"""
from __future__ import annotations

import calendar as _calendar
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

TOKYO = ZoneInfo("Asia/Tokyo")
UTC = timezone.utc

SETTLEMENT_DAYS: tuple[int, ...] = (5, 10, 15, 20, 25, 30)

# Tokyo clock times for the two trades.
T1_ENTRY = time(9, 30)
T1_EXIT = time(9, 55)
T2_ENTRY = time(9, 55)
T2_EXIT = time(10, 30)


def month_length(year: int, month: int) -> int:
    return _calendar.monthrange(year, month)[1]


def shift_to_weekday(d: date) -> date:
    """Saturday -> preceding Friday, Sunday -> preceding Friday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d - timedelta(days=2)
    return d


def nominal_to_settlement_date(year: int, month: int, day: int) -> date | None:
    if day < 1 or day > month_length(year, month):
        return None
    return shift_to_weekday(date(year, month, day))


def settlement_dates_for_month(year: int, month: int) -> list[date]:
    out: list[date] = []
    for day in SETTLEMENT_DAYS:
        d = nominal_to_settlement_date(year, month, day)
        if d is not None and d not in out:
            out.append(d)
    return sorted(out)


def is_settlement_date(d: date) -> bool:
    return d in settlement_dates_for_month(d.year, d.month)


def settlement_dates_between(start: date, end: date) -> list[date]:
    """Inclusive list of settlement dates between start and end."""
    out: list[date] = []
    if end < start:
        return out
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        for d in settlement_dates_for_month(y, m):
            if start <= d <= end:
                out.append(d)
        m += 1
        if m > 12:
            m = 1
            y += 1
    return out


def tokyo_now(now_utc: datetime | None = None) -> datetime:
    base = now_utc or datetime.now(UTC)
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    return base.astimezone(TOKYO)


def at_tokyo(d: date, t: time) -> datetime:
    return datetime(d.year, d.month, d.day, t.hour, t.minute, t.second, tzinfo=TOKYO)


def session_schedule(d: date) -> dict[str, datetime]:
    """The four scheduled Tokyo-time datetimes for a settlement date."""
    return {
        "t1_entry": at_tokyo(d, T1_ENTRY),
        "t1_exit": at_tokyo(d, T1_EXIT),
        "t2_entry": at_tokyo(d, T2_ENTRY),
        "t2_exit": at_tokyo(d, T2_EXIT),
    }


def next_settlement_date(from_date: date, include_today: bool = True) -> date:
    d = from_date if include_today else from_date + timedelta(days=1)
    for _ in range(70):
        if is_settlement_date(d):
            return d
        d += timedelta(days=1)
    return from_date


def describe_settlement(d: date) -> str:
    """Human explanation, including the weekend shift when it applies."""
    for day in SETTLEMENT_DAYS:
        nominal = nominal_to_settlement_date(d.year, d.month, day)
        if nominal == d:
            nominal_date = date(d.year, d.month, day) if day <= month_length(d.year, d.month) else None
            if nominal_date is None:
                return f"{d.isoformat()} (settlement day {day})"
            if nominal_date != d:
                return f"{d.isoformat()} - settlement day {day} falls on a weekend, shifted back to Friday"
            return f"{d.isoformat()} (settlement day {day})"
    return f"{d.isoformat()} - not a settlement date"
