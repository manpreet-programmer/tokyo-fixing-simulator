"""Cost sweep and breakeven (feature 4).

Re-runs the same backtest at a range of spread assumptions (slippage held at the
value asked for) and reports net P/L at each, plus the largest spread at which
net P/L is still zero. Nothing is estimated analytically: every point is a full
re-run of the backtester on the same candles with the same other costs.
"""
from __future__ import annotations

from typing import Any

from . import backtest as backtest_mod
from .csvdata import Candle


def run_at(candles: list[Candle], meta: dict[str, Any], settings: dict[str, Any],
           spread_pips: float, slippage_pips: float) -> dict[str, Any]:
    s = dict(settings)
    s["spread_pips"] = float(spread_pips)
    s["slippage_pips"] = float(slippage_pips)
    result = backtest_mod.run_backtest(candles, meta, s)
    return result["summary"]


def sweep(candles: list[Candle], meta: dict[str, Any], settings: dict[str, Any],
          slippage_pips: float | None = None, max_spread: float = 5.0,
          steps: int = 20) -> dict[str, Any]:
    slip = float(settings["slippage_pips"] if slippage_pips is None else slippage_pips)
    points: list[dict[str, float]] = []
    for i in range(steps + 1):
        spread = max_spread * i / steps
        summary = run_at(candles, meta, settings, spread, slip)
        points.append({
            "spread_pips": round(spread, 4),
            "net_pl": summary["total_net_pl"],
            "gross_pl": summary["gross_pl"],
            "costs": summary["total_costs"],
            "trades": summary["trades"],
        })

    breakeven = None
    for a, b in zip(points, points[1:]):
        if a["net_pl"] == 0:
            breakeven = a["spread_pips"]
            break
        if (a["net_pl"] > 0) != (b["net_pl"] > 0):
            span = b["net_pl"] - a["net_pl"]
            if span != 0:
                frac = -a["net_pl"] / span
                breakeven = a["spread_pips"] + frac * (b["spread_pips"] - a["spread_pips"])
            break
    if breakeven is None:
        if points and points[0]["net_pl"] <= 0:
            breakeven_note = "none - already below zero at 0 pips"
            breakeven_detail = "The strategy loses money even with zero spread, so there is no positive breakeven."
        else:
            breakeven_note = f"above {max_spread:g} pips"
            breakeven_detail = f"Net is still positive at {max_spread:g} pips, so the breakeven is beyond the sweep."
    else:
        breakeven_note = f"{breakeven:.2f} pips"
        breakeven_detail = (
            f"Net P/L is zero at a spread of about {breakeven:.2f} pips (slippage {slip:.2f} pips)."
        )

    return {
        "slippage_pips": slip,
        "max_spread_pips": max_spread,
        "points": points,
        "breakeven_spread_pips": breakeven,
        "breakeven_note": breakeven_note,
        "breakeven_detail": breakeven_detail,
        "current": run_at(candles, meta, settings,
                          float(settings["spread_pips"]), slip),
        "note": "Every point is a full re-run of the same backtest with only the spread changed.",
    }
