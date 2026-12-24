"""Gotobi (Tokyo Fixing) settlement date calendar and holiday loader."""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

from app.config import (
    HOLIDAYS_PATH,
    IST,
    JST,
    NOMINAL_SETTLEMENT_DAYS,
    RECORD_END_HM,
    RECORD_START_HM,
    T1_ENTRY_HM,
    T1_EXIT_HM,
    T2_ENTRY_HM,
    T2_EXIT_HM,
    UTC,
)


@dataclass(frozen=True)
class SettlementInfo:
    tokyo_date: date
    nominal_dates: tuple[str, ...] = field(default_factory=tuple)
    rolled_from_weekend: bool = False
    is_holiday: bool = False
    holiday_reason: str = ""

    @property
    def iso_date(self) -> str:
        return self.tokyo_date.isoformat()


def load_holidays(path: Path | None = None) -> dict[date, str]:
    """Load YYYY-MM-DD holiday dates with optional inline # comment reasons."""
    target = path or HOLIDAYS_PATH
    holidays: dict[date, str] = {}
    if not target.exists():
        return holidays
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        comment = ""
        if "#" in stripped:
            date_part, comment = stripped.split("#", 1)
            date_part = date_part.strip()
            comment = comment.strip()
        else:
            date_part = stripped
        try:
            d = date.fromisoformat(date_part)
        except ValueError:
            continue
        reason = f"Holiday ({comment})" if comment else "Holiday (data/holidays.txt)"
        holidays[d] = reason
    return holidays


def settlement_dates_for_month(
    year: int,
    month: int,
    holidays: dict[date, str] | None = None,
    nominal_days: tuple[int, ...] = NOMINAL_SETTLEMENT_DAYS,
) -> dict[date, SettlementInfo]:
    """Return deduplicated settlement dates for a given (year, month) in JST.

    Non-existent dates (e.g. Feb 30) are skipped.
    Saturday rolls back 1 day to Friday; Sunday rolls back 2 days to Friday.
    Two nominal dates mapping to the same resolved Friday are merged once.
    """
    hols = holidays if holidays is not None else {}
    _, days_in_month = calendar.monthrange(year, month)
    grouped: dict[date, tuple[list[str], bool]] = {}

    for day in nominal_days:
        if day < 1 or day > days_in_month:
            # e.g. February 30 does not exist -> skip
            continue
        nominal = date(year, month, day)
        weekday = nominal.weekday()  # Mon=0 .. Sat=5, Sun=6
        if weekday == 5:
            resolved = nominal - timedelta(days=1)
            rolled = True
        elif weekday == 6:
            resolved = nominal - timedelta(days=2)
            rolled = True
        else:
            resolved = nominal
            rolled = False

        if resolved not in grouped:
            grouped[resolved] = ([nominal.isoformat()], rolled)
        else:
            existing_nominals, existing_rolled = grouped[resolved]
            if nominal.isoformat() not in existing_nominals:
                existing_nominals.append(nominal.isoformat())
            grouped[resolved] = (existing_nominals, existing_rolled or rolled)

    result: dict[date, SettlementInfo] = {}
    for resolved_date in sorted(grouped.keys()):
        nominals, rolled = grouped[resolved_date]
        reason = hols.get(resolved_date, "")
        result[resolved_date] = SettlementInfo(
            tokyo_date=resolved_date,
            nominal_dates=tuple(nominals),
            rolled_from_weekend=rolled,
            is_holiday=bool(reason),
            holiday_reason=reason,
        )
    return result


def settlement_dates_in_range(
    start_date: date,
    end_date: date,
    holidays: dict[date, str] | None = None,
    nominal_days: tuple[int, ...] = NOMINAL_SETTLEMENT_DAYS,
) -> list[SettlementInfo]:
    """Return all deduplicated settlement dates between start_date and end_date inclusive."""
    if end_date < start_date:
        return []
    hols = holidays if holidays is not None else {}
    # Start one month early / end one month late in case a weekend roll crosses month edge
    y, m = start_date.year, start_date.month
    merged: dict[date, tuple[list[str], bool]] = {}
    while (y, m) <= (end_date.year, end_date.month):
        month_map = settlement_dates_for_month(y, m, holidays=hols, nominal_days=nominal_days)
        for d, info in month_map.items():
            if start_date <= d <= end_date:
                if d not in merged:
                    merged[d] = (list(info.nominal_dates), info.rolled_from_weekend)
                else:
                    noms, r = merged[d]
                    for n in info.nominal_dates:
                        if n not in noms:
                            noms.append(n)
                    merged[d] = (noms, r or info.rolled_from_weekend)
        if m == 12:
            y += 1
            m = 1
        else:
            m += 1

    out: list[SettlementInfo] = []
    for d in sorted(merged.keys()):
        noms, rolled = merged[d]
        reason = hols.get(d, "")
        out.append(
            SettlementInfo(
                tokyo_date=d,
                nominal_dates=tuple(noms),
                rolled_from_weekend=rolled,
                is_holiday=bool(reason),
                holiday_reason=reason,
            )
        )
    return out


def get_settlement_info(
    d: date, holidays: dict[date, str] | None = None
) -> SettlementInfo | None:
    """Return SettlementInfo if Tokyo date d is a settlement date, else None."""
    hols = holidays if holidays is not None else {}
    # Check current month and next month (only 1st day edge; safe to check current month)
    month_map = settlement_dates_for_month(d.year, d.month, holidays=hols)
    if d in month_map:
        return month_map[d]
    return None


def next_settlement_date(
    from_date: date,
    holidays: dict[date, str] | None = None,
    include_today: bool = True,
) -> SettlementInfo:
    """Find the next non-holiday settlement date on or after from_date."""
    hols = holidays if holidays is not None else {}
    cursor = from_date if include_today else from_date + timedelta(days=1)
    end = cursor + timedelta(days=90)
    for info in settlement_dates_in_range(cursor, end, holidays=hols):
        if not info.is_holiday:
            return info
    # Fallback if user blocked 90 days of holidays: search further
    end = cursor + timedelta(days=400)
    for info in settlement_dates_in_range(cursor, end, holidays=hols):
        if not info.is_holiday:
            return info
    # Return first settlement date regardless
    return settlement_dates_in_range(cursor, end, holidays={})[0]


def jst_dt(d: date, hm: tuple[int, int], second: int = 0) -> datetime:
    """Build a timezone-aware UTC datetime corresponding to a Tokyo wall-clock time."""
    return datetime.combine(d, time(hm[0], hm[1], second), tzinfo=JST).astimezone(UTC)


def session_schedule(
    d: date,
    t1_exit_hm: tuple[int, int] = T1_EXIT_HM,
    t2_entry_hm: tuple[int, int] = T2_ENTRY_HM,
) -> dict[str, str]:
    """Return session schedule timestamps in UTC ISO format plus human-readable labels."""
    mapping = {
        "record_start": jst_dt(d, RECORD_START_HM),
        "t1_entry": jst_dt(d, T1_ENTRY_HM),
        "t1_exit": jst_dt(d, t1_exit_hm),
        "t2_entry": jst_dt(d, t2_entry_hm),
        "t2_exit": jst_dt(d, T2_EXIT_HM),
        "record_end": jst_dt(d, RECORD_END_HM),
    }
    out: dict[str, str] = {"tokyo_date": d.isoformat()}
    for key, dt_utc in mapping.items():
        out[f"{key}_utc"] = dt_utc.isoformat()
        out[f"{key}_jst"] = dt_utc.astimezone(JST).strftime("%H:%M")
        out[f"{key}_ist"] = dt_utc.astimezone(IST).strftime("%H:%M")
    return out


def is_in_record_window(dt_utc: datetime) -> bool:
    """Return True if dt_utc falls inside 09:20–10:40 Asia/Tokyo inclusive."""
    t = dt_utc.astimezone(JST).time()
    start = time(RECORD_START_HM[0], RECORD_START_HM[1], 0)
    end = time(RECORD_END_HM[0], RECORD_END_HM[1], 0)
    return start <= t <= end
