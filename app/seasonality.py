"""Seasonality description across ALL days in the dataset (not just settlement dates)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from app.calendar_utils import load_holidays, settlement_dates_in_range
from app.config import HOLIDAYS_PATH, PIP
from app.csvdata import Dataset

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri"]


def _mean(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 2) if vals else None


def compute_seasonality(dataset: Dataset) -> dict:
    """Compute average pre/post-fixing pip moves by month, weekday, year, and 5m path."""
    if not dataset.start_date or not dataset.end_date:
        return {"banner": "Description, not proof.", "total_days": 0}

    holidays = load_holidays(HOLIDAYS_PATH)
    settlement_set = {
        info.tokyo_date
        for info in settlement_dates_in_range(dataset.start_date, dataset.end_date, holidays=holidays)
        if not info.is_holiday
    }

    by_month_pre: dict[int, list[float]] = defaultdict(list)
    by_month_post: dict[int, list[float]] = defaultdict(list)
    by_wd_pre: dict[int, list[float]] = defaultdict(list)
    by_wd_post: dict[int, list[float]] = defaultdict(list)
    by_year_pre: dict[int, list[float]] = defaultdict(list)
    by_year_post: dict[int, list[float]] = defaultdict(list)

    # 5-minute slots from 09:00 to 11:00 JST inclusive (25 slots)
    slots: list[tuple[int, int]] = []
    cur = datetime(2000, 1, 1, 9, 0)
    end = datetime(2000, 1, 1, 11, 0)
    while cur <= end:
        slots.append((cur.hour, cur.minute))
        cur += timedelta(minutes=5)

    path_all: dict[tuple[int, int], list[float]] = defaultdict(list)
    path_settle: dict[tuple[int, int], list[float]] = defaultdict(list)

    days_used = 0
    settlement_days_used = 0

    for d, hm_map in sorted(dataset.by_date_hm.items()):
        c0900 = hm_map.get((9, 0))
        c0930 = hm_map.get((9, 30))
        c0955 = hm_map.get((9, 55))
        c1030 = hm_map.get((10, 30))
        is_settle = d in settlement_set

        if c0930 and c0955:
            days_used += 1
            if is_settle:
                settlement_days_used += 1
            pre = (c0955.open - c0930.open) / PIP
            by_month_pre[d.month].append(pre)
            if d.weekday() < 5:
                by_wd_pre[d.weekday()].append(pre)
            by_year_pre[d.year].append(pre)

        if c0955 and c1030:
            post = (c1030.open - c0955.open) / PIP
            by_month_post[d.month].append(post)
            if d.weekday() < 5:
                by_wd_post[d.weekday()].append(post)
            by_year_post[d.year].append(post)

        base = c0900 or c0930
        if base:
            for slot in slots:
                c = hm_map.get(slot)
                if c:
                    diff = (c.open - base.open) / PIP
                    path_all[slot].append(diff)
                    if is_settle:
                        path_settle[slot].append(diff)

    by_month = [
        {
            "label": MONTH_NAMES[m - 1],
            "month": m,
            "pre_pips": _mean(by_month_pre[m]),
            "pre_n": len(by_month_pre[m]),
            "post_pips": _mean(by_month_post[m]),
            "post_n": len(by_month_post[m]),
        }
        for m in range(1, 13)
    ]

    by_weekday = [
        {
            "label": WEEKDAY_NAMES[w],
            "weekday": w,
            "pre_pips": _mean(by_wd_pre[w]),
            "pre_n": len(by_wd_pre[w]),
            "post_pips": _mean(by_wd_post[w]),
            "post_n": len(by_wd_post[w]),
        }
        for w in range(5)
    ]

    years = sorted(set(by_year_pre.keys()) | set(by_year_post.keys()))
    by_year = [
        {
            "label": str(y),
            "year": y,
            "pre_pips": _mean(by_year_pre[y]),
            "pre_n": len(by_year_pre[y]),
            "post_pips": _mean(by_year_post[y]),
            "post_n": len(by_year_post[y]),
        }
        for y in years
    ]

    intraday_path = [
        {
            "hm_jst": f"{h:02d}:{m:02d}",
            "all_days_pips": _mean(path_all[(h, m)]),
            "all_days_n": len(path_all[(h, m)]),
            "settlement_days_pips": _mean(path_settle[(h, m)]),
            "settlement_days_n": len(path_settle[(h, m)]),
        }
        for h, m in slots
    ]

    return {
        "banner": "Description, not proof.",
        "dataset_label": dataset.label,
        "is_synthetic": dataset.is_synthetic,
        "trust": "provisional" if dataset.is_synthetic else "validated",
        "total_days": len(dataset.by_date),
        "days_with_fixing_window": days_used,
        "settlement_days_used": settlement_days_used,
        "by_month": by_month,
        "by_weekday": by_weekday,
        "by_year": by_year,
        "intraday_path": intraday_path,
        "note": (
            "Covers every day present in the CSV (not just settlement dates). "
            "Intraday path shows mean pips from 09:00 JST open (or 09:30 if 09:00 is missing)."
        ),
    }
