"""Seasonality around the fixing, from an imported candle file (feature 8).

Descriptive only: average move 09:30->09:55 and 09:55->10:30 in pips, grouped
by month, weekday, year and across every day in the file (not only the
settlement dates), plus the average path 09:00->11:00 in 5-minute steps with a
band across days. Nothing is extrapolated; every cell reports its own n.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, time, timedelta
from typing import Any

from . import calendar_utils as cal
from .csvdata import Candle

PATH_START_MIN = 9 * 60
PATH_END_MIN = 11 * 60
PATH_STEP_MIN = 5
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _covering(times: list[datetime], candles: list[Candle], when: datetime,
              interval_seconds: float) -> int | None:
    idx = bisect_right(times, when) - 1
    if idx < 0:
        return None
    if (when - candles[idx].dt).total_seconds() < max(interval_seconds, 1.0):
        return idx
    return None


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _sd(values: list[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    m = sum(values) / n
    return (sum((v - m) ** 2 for v in values) / (n - 1)) ** 0.5


def _group_rows(records: list[dict[str, Any]], key_fn, order: list[str]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        buckets.setdefault(key_fn(rec), []).append(rec)
    rows = []
    for key in order:
        if key not in buckets:
            continue
        items = buckets[key]
        m1 = [r["m1"] for r in items]
        m2 = [r["m2"] for r in items]
        rows.append({
            "key": key,
            "n": len(items),
            "mean1": _mean(m1),
            "mean2": _mean(m2),
            "up1_pct": 100.0 * sum(1 for v in m1 if v > 0) / len(m1),
            "down2_pct": 100.0 * sum(1 for v in m2 if v < 0) / len(m2),
            "sd1": _sd(m1),
            "sd2": _sd(m2),
        })
    return rows


def build_seasonality(candles: list[Candle], interval_seconds: float) -> dict[str, Any]:
    if not candles:
        raise ValueError("No candles supplied.")
    interval = float(interval_seconds or 0) or 300.0

    by_day: dict[str, list[Candle]] = {}
    for c in candles:
        by_day.setdefault(c.dt.astimezone(cal.TOKYO).date().isoformat(), []).append(c)

    records: list[dict[str, Any]] = []
    path_points: list[list[float]] = []
    path_times: list[str] = []
    for i in range(PATH_START_MIN, PATH_END_MIN + 1, PATH_STEP_MIN):
        path_times.append(f"{i // 60:02d}:{i % 60:02d}")

    for date_str in sorted(by_day):
        day = by_day[date_str]
        day.sort(key=lambda c: c.dt)
        times = [c.dt.astimezone(cal.TOKYO) for c in day]
        d = datetime.fromisoformat(date_str).date()

        i930 = _covering(times, day, cal.at_tokyo(d, time(9, 30)), interval)
        i955 = _covering(times, day, cal.at_tokyo(d, time(9, 55)), interval)
        i1030 = _covering(times, day, cal.at_tokyo(d, time(10, 30)), interval)
        if i930 is not None and i955 is not None and i1030 is not None:
            p930 = day[i930].open
            p955 = day[i955].open
            p1030 = day[i1030].open
            records.append({
                "date": date_str,
                "month": MONTH_NAMES[d.month - 1],
                "weekday": WEEKDAY_NAMES[d.weekday()],
                "year": str(d.year),
                "m1": (p955 - p930) * 100.0,
                "m2": (p1030 - p955) * 100.0,
                "settlement": cal.is_settlement_date(d),
            })

        base_idx = _covering(times, day, cal.at_tokyo(d, time(9, 0)), interval)
        if base_idx is None:
            continue
        base = day[base_idx].open
        row: list[float] = []
        for i in range(PATH_START_MIN, PATH_END_MIN + 1, PATH_STEP_MIN):
            idx = _covering(times, day, cal.at_tokyo(d, time(i // 60, i % 60)), interval)
            row.append((day[idx].open - base) * 100.0 if idx is not None else float("nan"))
        path_points.append(row)

    if not records:
        raise ValueError("No day in this file has candles covering 09:30, 09:55 and 10:30 Tokyo.")

    month_order = [m for m in MONTH_NAMES]
    weekday_order = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    year_order = sorted({r["year"] for r in records})

    groups = {
        "all": _group_rows(records, lambda r: "All days", ["All days"]),
        "month": _group_rows(records, lambda r: r["month"], month_order),
        "weekday": _group_rows(records, lambda r: r["weekday"], weekday_order),
        "year": _group_rows(records, lambda r: r["year"], year_order),
    }

    path_mean: list[float | None] = []
    path_lo: list[float | None] = []
    path_hi: list[float | None] = []
    path_n: list[int] = []
    for col in range(len(path_times)):
        vals = [row[col] for row in path_points if row[col] == row[col]]  # drop NaN
        if not vals:
            path_mean.append(None); path_lo.append(None); path_hi.append(None); path_n.append(0)
            continue
        m = sum(vals) / len(vals)
        s = _sd(vals)
        path_mean.append(m); path_lo.append(m - s); path_hi.append(m + s); path_n.append(len(vals))

    settlement_days = sum(1 for r in records if r["settlement"])
    return {
        "label": "description, not proof",
        "days": len(records),
        "settlement_days": settlement_days,
        "non_settlement_days": len(records) - settlement_days,
        "groups": groups,
        "path": {"times": path_times, "mean": path_mean, "lo": path_lo, "hi": path_hi,
                 "n": path_n, "band": "mean +/- 1 standard deviation across days"},
        "note": (
            "Every day in the file that has candles covering 09:30, 09:55 and 10:30 Tokyo is "
            "included, not only the 5/10/15/20/25/30 settlement dates. Pips are USD/JPY pips "
            "(0.01). Cells with a small n are noise."
        ),
    }
