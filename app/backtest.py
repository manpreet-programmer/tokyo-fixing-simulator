"""Historical backtester.

Applies the identical rules to 5-minute (or finer) USD/JPY candles:

  * entries at the open of the candle covering 09:30 / 09:55 Tokyo,
  * exits at the open of the candle covering 09:55 / 10:30 Tokyo,
  * 0.5% stop loss checked candle by candle between entry and exit
    (a candle that opens beyond the stop fills at its open, which is the
    conservative assumption),
  * identical cost model to the live engine (spread, slippage, commission),
  * settlement calendar 5/10/15/20/25/30 with weekend shift to Friday.

Only data up to and including the candle being used is ever read: a trade
cannot see prices that had not printed yet.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import date, datetime, time, timedelta
from typing import Any

from . import accounting
from . import calendar_utils as cal
from . import quality as quality_mod
from . import variants as variants_mod
from .config import PIP_SIZE_USDJPY
from .csvdata import Candle


def _covering_index(times: list[datetime], candles: list[Candle], when: datetime,
                    interval_seconds: float) -> int | None:
    idx = bisect_right(times, when) - 1
    if idx < 0:
        return None
    window = max(interval_seconds, 1.0)
    if (when - candles[idx].dt).total_seconds() < window:
        return idx
    return None


def run_backtest(candles: list[Candle], meta: dict[str, Any], settings: dict[str, Any],
                 label: str = "", variant: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the strategy. With no `variant` this is exactly the original rule.

    A `variant` is a dict of toggles from `app/variants.py`; it is applied on
    top of the same candles and the same costs, and the result is labelled
    "variant, not a discovery".
    """
    if not candles:
        raise ValueError("No candles supplied.")

    interval = float(meta.get("interval_seconds") or 0.0) or 300.0
    spread_px = float(settings["spread_pips"]) * PIP_SIZE_USDJPY
    slip_px = float(settings["slippage_pips"]) * PIP_SIZE_USDJPY
    commission = float(settings["commission_usd"])
    stop_pct = float(settings["stop_loss_pct"]) / 100.0
    notional_fraction = float(settings["notional_fraction"])

    toggles = variants_mod.normalise(variant) if variant else dict(variants_mod.DEFAULT_TOGGLES)
    variant_active = not variants_mod.is_default(toggles)
    if variant_active and toggles["stop_loss_pct"] != variants_mod.DEFAULT_TOGGLES["stop_loss_pct"]:
        stop_pct = float(toggles["stop_loss_pct"]) / 100.0
    variant_skips: list[dict[str, Any]] = []

    # index candles by Tokyo date
    by_day: dict[date, list[Candle]] = {}
    for c in candles:
        by_day.setdefault(c.dt.astimezone(cal.TOKYO).date(), []).append(c)
    day_times: dict[date, list[datetime]] = {}
    for d, rows in by_day.items():
        rows.sort(key=lambda x: x.dt)
        day_times[d] = [r.dt.astimezone(cal.TOKYO) for r in rows]

    first_day = candles[0].dt.astimezone(cal.TOKYO).date()
    last_day = candles[-1].dt.astimezone(cal.TOKYO).date()
    settlement_days = cal.settlement_dates_between(first_day, last_day)

    balance = float(settings["starting_balance"])
    starting_balance = balance
    equity: list[dict[str, Any]] = [{"date": first_day.isoformat(), "balance": balance}]

    sessions: list[dict[str, Any]] = []
    movements: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    trade_records: list[dict[str, Any]] = []

    for d in settlement_days:
        rows = by_day.get(d)
        times = day_times.get(d)
        schedule = cal.session_schedule(d)
        if not rows or not times:
            skipped.append({"date": d.isoformat(), "reason": "No candle data for this date."})
            continue

        i_930 = _covering_index(times, rows, schedule["t1_entry"], interval)
        i_955 = _covering_index(times, rows, schedule["t1_exit"], interval)
        i_1030 = _covering_index(times, rows, schedule["t2_exit"], interval)
        if i_930 is None or i_955 is None or i_1030 is None:
            missing = [name for name, idx in (("09:30", i_930), ("09:55", i_955), ("10:30", i_1030)) if idx is None]
            skipped.append({
                "date": d.isoformat(),
                "reason": f"No candle covering {', '.join(missing)} Tokyo - settlement skipped rather than filled in.",
            })
            continue

        p930 = rows[i_930].open
        p955 = rows[i_955].open
        p1030 = rows[i_1030].open

        # --- variant: trade-1 exit time (trade 2 enters at the same instant) -- #
        i_exit = i_955
        if variant_active and toggles["t1_exit_time"] != "09:55":
            hh, mm = toggles["t1_exit_time"].split(":")
            alt = _covering_index(times, rows, cal.at_tokyo(d, time(int(hh), int(mm))), interval)
            if alt is None or alt <= i_930 or alt >= i_1030:
                skipped.append({
                    "date": d.isoformat(),
                    "reason": f"Variant exit time {toggles['t1_exit_time']} has no usable candle "
                              "between 09:30 and 10:30 - day skipped.",
                })
                continue
            i_exit = alt
        p_exit = rows[i_exit].open

        # --- variant: entry filter for trade 1, using candles up to 09:30 only #
        entry_allowed = True
        filter_detail = ""
        if variant_active and toggles["entry_filter"] != "none":
            entry_allowed, filter_detail = variants_mod.evaluate_entry_filter(
                rows[: i_930 + 1], times[: i_930 + 1], i_930, toggles["entry_filter"])
            if not entry_allowed:
                variant_skips.append({"date": d.isoformat(), "trade": "T1", "detail": filter_detail})

        # Directional observations are recorded even when a trade is stopped out.
        movements.append({
            "date": d.isoformat(),
            "p930": p930,
            "p955": p955,
            "p1030": p1030,
            "delta_1": p955 - p930,
            "delta_2": p1030 - p955,
            "rose_1": p955 > p930,
            "fell_2": p1030 < p955,
        })

        session = {
            "tokyo_date": d.isoformat(),
            "balance_before": balance,
            "trades": [],
            "warnings": [],
            "variant_skips": [],
        }
        session_net = 0.0
        session_gross = 0.0
        session_costs = 0.0
        t1_stopped = False

        for trade_label, direction, entry_idx, exit_idx, entry_mid, exit_mid in (
            ("T1", accounting.BUY, i_930, i_exit, p930, p_exit),
            ("T2", accounting.SHORT, i_exit, i_1030, p_exit, p1030),
        ):
            if trade_label == "T1" and not entry_allowed:
                session["variant_skips"].append({"trade": "T1", "detail": filter_detail})
                continue
            if trade_label == "T2" and variant_active and toggles["skip_t2_if_t1_stopped"] and t1_stopped:
                session["variant_skips"].append({
                    "trade": "T2", "detail": "trade 1 was stopped out, so trade 2 is skipped by the variant",
                })
                variant_skips.append({"date": d.isoformat(), "trade": "T2",
                                      "detail": "trade 1 stopped out"})
                continue
            notional = min(balance * notional_fraction, balance)
            entry_fill = accounting.entry_fill_price(direction, entry_mid, spread_px, slip_px)
            stop = accounting.stop_price(direction, entry_fill, stop_pct)

            stopped = False
            exit_price = exit_mid
            exit_reason = "scheduled"
            for k in range(entry_idx, exit_idx):
                candle = rows[k]
                if direction == accounting.BUY and candle.low <= stop:
                    exit_price = min(candle.open, stop)
                    stopped = True
                elif direction == accounting.SHORT and candle.high >= stop:
                    exit_price = max(candle.open, stop)
                    stopped = True
                if stopped:
                    exit_reason = "stop"
                    break
            if not stopped:
                if direction == accounting.BUY and rows[exit_idx].open <= stop:
                    exit_price = rows[exit_idx].open
                    exit_reason = "stop_gap"
                elif direction == accounting.SHORT and rows[exit_idx].open >= stop:
                    exit_price = rows[exit_idx].open
                    exit_reason = "stop_gap"

            pnl = accounting.trade_pnl(direction, entry_mid, exit_price, notional,
                                       spread_px, slip_px, commission)
            trade = {
                "label": trade_label,
                "direction": direction,
                "status": "stopped" if exit_reason.startswith("stop") else "closed",
                "entry_time": rows[entry_idx].dt.isoformat(),
                "exit_time": rows[exit_idx].dt.isoformat(),
                "entry_mid": entry_mid,
                "exit_mid": exit_price,
                "entry_fill": pnl["entry_fill"],
                "exit_fill": pnl["exit_fill"],
                "stop_price": stop,
                "notional_usd": notional,
                "gross_pl": pnl["gross_pl"],
                "spread_cost": pnl["spread_cost"],
                "slippage_cost": pnl["slippage_cost"],
                "commission": pnl["commission"],
                "net_pl": pnl["net_pl"],
                "exit_reason": exit_reason,
                "return_pct": (pnl["net_pl"] / notional * 100.0) if notional else 0.0,
            }
            trade_records.append({**trade, "date": d.isoformat()})
            session["trades"].append(trade)
            if trade_label == "T1" and exit_reason.startswith("stop"):
                t1_stopped = True
            session_net += pnl["net_pl"]
            session_gross += pnl["gross_pl"]
            session_costs += pnl["total_costs"]
            balance += pnl["net_pl"]

        session.update({
            "balance_after": balance,
            "gross_pl": session_gross,
            "costs": session_costs,
            "net_pl": session_net,
            "warnings": session["warnings"],
        })
        sessions.append(session)
        equity.append({"date": d.isoformat(), "balance": balance})

    # ---------------------------------------------------------------- stats
    nets = [t["net_pl"] for t in trade_records]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    total_net = sum(nets)
    peak = starting_balance
    max_dd = 0.0
    max_dd_pct = 0.0
    for point in equity:
        bal = point["balance"]
        peak = max(peak, bal)
        dd = peak - bal
        if dd > max_dd:
            max_dd = dd
            max_dd_pct = (dd / peak * 100.0) if peak else 0.0

    def _bucket(key_fn):
        buckets: dict[str, dict[str, Any]] = {}
        for t in trade_records:
            key = key_fn(datetime.fromisoformat(t["entry_time"]).astimezone(cal.TOKYO))
            b = buckets.setdefault(key, {"label": key, "trades": 0, "net_pl": 0.0,
                                         "gross_pl": 0.0, "costs": 0.0, "wins": 0, "losses": 0})
            b["trades"] += 1
            b["net_pl"] += t["net_pl"]
            b["gross_pl"] += t["gross_pl"]
            b["costs"] += t["spread_cost"] + t["slippage_cost"] + t["commission"]
            if t["net_pl"] > 0:
                b["wins"] += 1
            elif t["net_pl"] < 0:
                b["losses"] += 1
        return sorted(buckets.values(), key=lambda x: x["label"])

    both = sum(1 for m in movements if m["rose_1"] and m["fell_2"])
    only_first = sum(1 for m in movements if m["rose_1"] and not m["fell_2"])
    only_second = sum(1 for m in movements if not m["rose_1"] and m["fell_2"])
    neither = sum(1 for m in movements if not m["rose_1"] and not m["fell_2"])

    return {
        "kind": "backtest",
        "label": label or meta.get("label") or meta.get("file", "imported CSV"),
        "dataset": meta,
        "settings": dict(settings),
        "period": {"from": first_day.isoformat(), "to": last_day.isoformat()},
        "summary": {
            "starting_balance": starting_balance,
            "ending_balance": balance,
            "total_net_pl": total_net,
            "total_return_pct": (total_net / starting_balance * 100.0) if starting_balance else 0.0,
            "settlement_dates": len(settlement_days),
            "sessions_traded": len(sessions),
            "sessions_skipped": len(skipped),
            "trades": len(trade_records),
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate_pct": (len(wins) / len(trade_records) * 100.0) if trade_records else 0.0,
            "average_net_per_trade": (total_net / len(trade_records)) if trade_records else 0.0,
            "average_return_pct_per_trade": (
                sum(t["return_pct"] for t in trade_records) / len(trade_records)
                if trade_records else 0.0
            ),
            "profit_factor": (gross_profit / gross_loss) if gross_loss > 0 else (
                None if not gross_profit else float("inf")
            ),
            "gross_pl": sum(t["gross_pl"] for t in trade_records),
            "total_costs": sum(t["spread_cost"] + t["slippage_cost"] + t["commission"]
                               for t in trade_records),
            "max_drawdown": max_dd,
            "max_drawdown_pct": max_dd_pct,
            "stopped_out": sum(1 for t in trade_records if t["exit_reason"].startswith("stop")),
        },
        "directional": {
            "settlement_days_measured": len(movements),
            "rose_0930_0955": sum(1 for m in movements if m["rose_1"]),
            "fell_0955_1030": sum(1 for m in movements if m["fell_2"]),
            "both": both,
            "only_first": only_first,
            "only_second": only_second,
            "neither": neither,
            "both_pct": (both / len(movements) * 100.0) if movements else 0.0,
            "neither_pct": (neither / len(movements) * 100.0) if movements else 0.0,
        },
        "monthly": _bucket(lambda dt: dt.strftime("%Y-%m")),
        "yearly": _bucket(lambda dt: dt.strftime("%Y")),
        "equity_curve": equity,
        "sessions": sessions[-400:],
        "skipped_dates": skipped,
        "variant": {
            "active": variant_active,
            "is_default": not variant_active,
            "label": "variant, not a discovery" if variant_active else "original rule",
            "toggles": toggles,
            "described": variants_mod.describe(toggles),
            "skipped_by_variant": variant_skips,
            "look_ahead": {
                "entry_filter": toggles["entry_filter"],
                "condition": variants_mod.FILTER_CONDITIONS.get(toggles["entry_filter"]),
                "uses_data_until": "09:30 Asia/Tokyo" if toggles["entry_filter"] != "none" else None,
                "reads_after_decision": False,
            },
        },
        "data_quality": quality_mod.summarise_for_dates(
            quality_mod.score_days(candles, interval),
            [s["tokyo_date"] for s in sessions],
        ),
        "notes": [
            "Historical results and live simulation results are stored and shown separately.",
            "Entries and exits use only the candle covering that instant; the stop is checked on "
            "every candle between entry and exit, and a gap through the stop fills at the candle open.",
            "Costs use the same spread, slippage and commission assumptions as the live simulator.",
        ],
    }
