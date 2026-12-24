"""Rule variants for the Variant lab (feature 2).

A variant is the same backtester with one or two extra conditions. The default
rule is never modified: `run_backtest` behaves identically when no variant is
passed (asserted in the selftest).

Look-ahead rule: a condition evaluated at a decision time may read only candles
at or before that time. `evaluate_entry_filter` is handed a list that the
caller has already sliced to the decision candle, so it cannot see the future.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import datetime
from typing import Any

from .csvdata import Candle

DEFAULT_TOGGLES: dict[str, Any] = {
    "entry_filter": "none",
    "skip_t2_if_t1_stopped": False,
    "t1_exit_time": "09:55",
    "stop_loss_pct": 0.5,
}

OPTIONS: dict[str, list[Any]] = {
    "entry_filter": ["none", "0930_rose", "0930_fell"],
    "skip_t2_if_t1_stopped": [False, True],
    "t1_exit_time": ["09:55", "10:00", "10:15"],
    "stop_loss_pct": [0.5, 0.3],
}

LABELS = {
    "entry_filter": {
        "none": "no entry filter",
        "0930_rose": "only buy if 09:00 to 09:30 rose",
        "0930_fell": "only buy if 09:00 to 09:30 fell",
    },
    "skip_t2_if_t1_stopped": {False: "always take trade 2", True: "skip trade 2 if trade 1 was stopped out"},
    "t1_exit_time": {"09:55": "exit trade 1 at 09:55", "10:00": "exit trade 1 at 10:00",
                     "10:15": "exit trade 1 at 10:15"},
    "stop_loss_pct": {0.5: "stop 0.5%", 0.3: "stop 0.3%"},
}

FILTER_CONDITIONS = {
    "none": None,
    "0930_rose": "open of the candle covering 09:30 > open of the candle covering 09:00",
    "0930_fell": "open of the candle covering 09:30 < open of the candle covering 09:00",
}


def normalise(toggles: dict[str, Any] | None) -> dict[str, Any]:
    """Validate a toggle dict; unknown keys are ignored, bad values raise."""
    out = dict(DEFAULT_TOGGLES)
    if not toggles:
        return out
    for key, value in toggles.items():
        if key not in OPTIONS:
            continue
        if key == "skip_t2_if_t1_stopped":
            value = bool(value)
        elif key == "stop_loss_pct":
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise ValueError("stop_loss_pct must be a number")
        if value not in OPTIONS[key]:
            raise ValueError(f"{key} must be one of {OPTIONS[key]}")
        out[key] = value
    return out


def is_default(toggles: dict[str, Any]) -> bool:
    return all(toggles.get(k) == v for k, v in DEFAULT_TOGGLES.items())


def describe(toggles: dict[str, Any]) -> list[str]:
    lines = [LABELS[k][toggles[k]] for k in DEFAULT_TOGGLES]
    return [line for line in lines if line not in ("no entry filter", "always take trade 2",
                                                   "exit trade 1 at 09:55", "stop 0.5%")]


def evaluate_entry_filter(candles_upto_decision: list[Candle], times_upto_decision: list[datetime],
                          decision_idx: int, name: str) -> tuple[bool, str]:
    """Decide whether the 09:30 trade is taken, using only data up to 09:30.

    `candles_upto_decision` must already be sliced so that its last element is
    the decision candle. This function never looks beyond that index.
    """
    if name == "none":
        return True, "no filter"
    if decision_idx < 0 or decision_idx >= len(candles_upto_decision):
        return False, "decision candle missing"
    decision = candles_upto_decision[decision_idx]
    # the 09:00 candle: the last candle at or before 09:00 Tokyo
    tokyo_decision = times_upto_decision[decision_idx]
    base_time = tokyo_decision.replace(hour=9, minute=0, second=0, microsecond=0)
    idx = bisect_right(times_upto_decision[: decision_idx + 1], base_time) - 1
    if idx < 0:
        return False, "no candle covering 09:00 - filter cannot be evaluated, trade skipped"
    p0900 = candles_upto_decision[idx].open
    p0930 = decision.open
    rose = p0930 > p0900
    if name == "0930_rose":
        allowed = rose
        what = "rose" if rose else "did not rise"
    else:
        allowed = not rose and p0930 < p0900
        what = "fell" if allowed else "did not fall"
    detail = f"09:00 open {p0900:.3f} -> 09:30 open {p0930:.3f}: {what}"
    return allowed, detail
