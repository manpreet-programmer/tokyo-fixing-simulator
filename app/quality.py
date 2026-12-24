"""Data-quality scoring for imported candle files (feature 7).

For every Tokyo date in a file: how many bars were present in the session
window 09:20-10:40 against how many a complete file would have, how many are
missing, how many separate gaps there are, and whether the three decision
candles (09:30, 09:55, 10:30) exist.

Nothing here repairs or fills data: it only scores what was given.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

from . import calendar_utils as cal
from .csvdata import Candle

WINDOW_START_MIN = 9 * 60 + 20      # 09:20 Tokyo
WINDOW_END_MIN = 10 * 60 + 40       # 10:40 Tokyo
DECISION_MINUTES = (9 * 60 + 30, 9 * 60 + 55, 10 * 60 + 30)


def expected_window_bars(interval_seconds: float) -> int:
    if interval_seconds <= 0:
        return 0
    return max(0, int(((WINDOW_END_MIN - WINDOW_START_MIN) * 60) // interval_seconds))


def _covering(times: list[datetime], candles: list[Candle], when: datetime,
              interval_seconds: float) -> int | None:
    from bisect import bisect_right
    idx = bisect_right(times, when) - 1
    if idx < 0:
        return None
    if (when - candles[idx].dt).total_seconds() < max(interval_seconds, 1.0):
        return idx
    return None


def score_days(candles: list[Candle], interval_seconds: float) -> dict[str, Any]:
    """Per-day quality rows plus a summary."""
    if not candles:
        return {"days": [], "counts": {"good": 0, "ok": 0, "poor": 0, "closed": 0},
                "verdict": "no data", "warning": "No candles were supplied."}

    interval = float(interval_seconds or 0) or 300.0
    expected = expected_window_bars(interval)
    by_day: dict[str, list[Candle]] = {}
    for c in candles:
        by_day.setdefault(c.dt.astimezone(cal.TOKYO).date().isoformat(), []).append(c)

    rows: list[dict[str, Any]] = []
    for date_str in sorted(by_day):
        day = by_day[date_str]
        day.sort(key=lambda c: c.dt)
        times = [c.dt.astimezone(cal.TOKYO) for c in day]
        present = 0
        present_minutes: set[int] = set()
        for t in times:
            m = t.hour * 60 + t.minute
            if WINDOW_START_MIN <= m < WINDOW_END_MIN:
                present += 1
                present_minutes.add(m)
        missing = max(0, expected - present)

        # count runs of missing bars inside the window
        gaps = 0
        max_gap = 0
        run = 0
        if interval > 0:
            step_min = interval / 60.0
            m = float(WINDOW_START_MIN)
            while m < WINDOW_END_MIN:
                if int(m) in present_minutes:
                    if run:
                        gaps += 1
                        max_gap = max(max_gap, run)
                    run = 0
                else:
                    run += 1
                m += step_min
            if run:
                gaps += 1
                max_gap = max(max_gap, run)

        decision_present = []
        for dm in DECISION_MINUTES:
            when = cal.at_tokyo(datetime.fromisoformat(date_str).date(),
                                time(dm // 60, dm % 60))
            decision_present.append(_covering(times, day, when, interval) is not None)
        has_decisions = all(decision_present)

        weekday = datetime.fromisoformat(date_str).date().weekday()
        if weekday >= 5:
            badge = "closed"          # weekend: the market is shut, not missing data
        elif missing == 0 and has_decisions:
            badge = "good"
        elif missing <= 2 and has_decisions:
            badge = "ok"
        else:
            badge = "poor"

        rows.append({
            "date": date_str,
            "settlement": cal.is_settlement_date(datetime.fromisoformat(date_str).date()),
            "bars_present": present,
            "bars_expected": expected,
            "missing": missing,
            "gaps": gaps,
            "max_gap_bars": max_gap,
            "decision_candles": decision_present,
            "has_decision_candles": has_decisions,
            "badge": badge,
        })

    counts = {"good": 0, "ok": 0, "poor": 0, "closed": 0}
    for r in rows:
        counts[r["badge"]] += 1
    poor_days = [r["date"] for r in rows if r["badge"] == "poor"]
    warning = ""
    if counts["poor"]:
        warning = (
            f"{counts['poor']} day(s) scored POOR in the 09:20-10:40 window "
            f"({', '.join(poor_days[:6])}{'...' if len(poor_days) > 6 else ''}); "
            "backtest results that include them rest on incomplete data."
        )
    verdict = "good" if counts["poor"] == 0 and counts["ok"] == 0 else (
        "ok" if counts["poor"] == 0 else "poor")
    return {
        "days": rows,
        "counts": counts,
        "poor_days": poor_days,
        "verdict": verdict,
        "warning": warning,
        "expected_window_bars": expected,
        "interval_seconds": interval,
        "window": "09:20-10:40 Asia/Tokyo",
    }


def summarise_for_dates(quality: dict[str, Any], dates: list[str]) -> dict[str, Any]:
    """Restrict a full quality report to the settlement dates a backtest used."""
    wanted = set(dates)
    rows = [r for r in quality.get("days", []) if r["date"] in wanted]
    counts = {"good": 0, "ok": 0, "poor": 0, "closed": 0}
    for r in rows:
        counts[r["badge"]] += 1
    poor = [r["date"] for r in rows if r["badge"] == "poor"]
    warning = ""
    if poor:
        warning = (
            f"{len(poor)} settlement day(s) used by this backtest scored POOR in the "
            f"09:20-10:40 window: {', '.join(poor[:6])}{'...' if len(poor) > 6 else ''}. "
            "Those results rest on incomplete data."
        )
    return {
        "days_used": len(rows),
        "counts": counts,
        "poor_days": poor,
        "warning": warning,
        "rows": rows,
    }
