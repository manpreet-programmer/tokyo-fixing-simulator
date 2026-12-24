"""No-look-ahead backtest engine on 5-minute USD/JPY candles.

Strict guarantees:
- Entry is the OPEN of the candle covering the entry time (09:30 / 09:55 JST).
- Exit is the OPEN of the candle covering the exit time (09:55 / 10:30 JST).
- Stop loss is checked only on candles between entry and exit:
  * Entry candle: intrabar high/low check after entering at open -> fills at stop_price.
  * Interior candles: if open is beyond stop -> fills at open (STOP_GAP);
    else if low/high crosses stop -> fills at stop_price (STOP_LOSS).
  * Exit candle: contributes ONLY its open!
- Settlement dates with no usable candles are SESSION_SKIPPED, never scored 0.
- Costs reconcile identically: gross - spread - slippage - commission == net.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from app.accounting import (
    calculate_trade_pl,
    compute_notional_usd,
    compute_stop_price,
    entry_fill_price,
    summarize_trades_metrics,
)
from app.analysis import analyze_sessions
from app.calendar_utils import (
    load_holidays,
    session_schedule,
    settlement_dates_in_range,
)
from app.config import HOLIDAYS_PATH, T1_ENTRY_HM, T1_EXIT_HM, T2_ENTRY_HM, T2_EXIT_HM
from app.csvdata import Candle, Dataset
from app.report import build_session_report


def _hm_to_str(hm: tuple[int, int]) -> str:
    return f"{hm[0]:02d}:{hm[1]:02d}"


def _run_single_trade(
    trade_id: int,
    label: str,
    side: str,
    day_candles_hm: dict[tuple[int, int], Candle],
    day_candles_sorted: list[Candle],
    entry_hm: tuple[int, int],
    exit_hm: tuple[int, int],
    sched: dict[str, str],
    balance_for_sizing: float,
    settings: dict[str, float],
    stop_loss_pct: float | None = None,
) -> dict:
    prefix = "t1" if trade_id == 1 else "t2"
    stop_pct = float(settings["stop_loss_pct"] if stop_loss_pct is None else stop_loss_pct)

    base = {
        "id": trade_id,
        "label": label,
        "side": side,
        "status": "MISSED",
        "scheduled_entry_utc": sched.get(f"{prefix}_entry_utc"),
        "scheduled_exit_utc": sched.get(f"{prefix}_exit_utc"),
        "scheduled_entry_jst": _hm_to_str(entry_hm),
        "scheduled_exit_jst": _hm_to_str(exit_hm),
        "entry_ts": None,
        "entry_quote_ts": None,
        "exit_ts": None,
        "exit_quote_ts": None,
        "entry_mid": None,
        "exit_mid": None,
        "entry_fill": None,
        "exit_fill": None,
        "stop_price": None,
        "notional_usd": 0.0,
        "units": 0.0,
        "gross_pl": 0.0,
        "spread_cost": 0.0,
        "slippage_cost": 0.0,
        "commission": 0.0,
        "total_costs": 0.0,
        "net_pl": 0.0,
        "return_pct": 0.0,
        "pips_mid": 0.0,
        "exit_reason": None,
        "stop_fill_note": None,
        "late_note": None,
        "reason": None,
        "bid_at_entry": None,
        "ask_at_entry": None,
    }

    entry_candle = day_candles_hm.get(entry_hm)
    exit_candle = day_candles_hm.get(exit_hm)
    if entry_candle is None or exit_candle is None:
        missing = []
        if entry_candle is None:
            missing.append(f"{_hm_to_str(entry_hm)} JST")
        if exit_candle is None:
            missing.append(f"{_hm_to_str(exit_hm)} JST")
        base["reason"] = f"Missing candle(s): {', '.join(missing)}."
        return base

    notional = compute_notional_usd(balance_for_sizing, settings["notional_fraction"])
    entry_mid = entry_candle.open
    ef = entry_fill_price(side, entry_mid, settings["spread_pips"], settings["slippage_pips"])
    stop_price = compute_stop_price(side, ef, stop_pct)

    # Check stop ONLY on candles with entry_hm <= c.hm < exit_hm.
    # Exit candle contributes ONLY its open!
    exit_mid = exit_candle.open
    exit_ts = exit_candle.ts_utc
    exit_reason = "TIME_EXIT"
    stop_fill_note = None

    for c in day_candles_sorted:
        if c.ts_utc < entry_candle.ts_utc:
            continue
        if c.ts_utc >= exit_candle.ts_utc:
            break
        is_entry_bar = c.ts_utc == entry_candle.ts_utc
        if side == "LONG":
            if not is_entry_bar and c.open <= stop_price:
                exit_mid = c.open
                exit_ts = c.ts_utc
                exit_reason = "STOP_GAP"
                stop_fill_note = (
                    f"Candle at {c.ts_jst.strftime('%H:%M')} JST opened at USD/JPY {c.open:.3f}, "
                    f"beyond stop {stop_price:.3f}; filled at candle open."
                )
                break
            if c.low <= stop_price:
                exit_mid = stop_price
                exit_ts = c.ts_utc
                exit_reason = "STOP_LOSS"
                stop_fill_note = (
                    f"Candle at {c.ts_jst.strftime('%H:%M')} JST crossed stop {stop_price:.3f}; "
                    "filled at stop level (before exit spread & slippage)."
                )
                break
        else:  # SHORT
            if not is_entry_bar and c.open >= stop_price:
                exit_mid = c.open
                exit_ts = c.ts_utc
                exit_reason = "STOP_GAP"
                stop_fill_note = (
                    f"Candle at {c.ts_jst.strftime('%H:%M')} JST opened at USD/JPY {c.open:.3f}, "
                    f"beyond stop {stop_price:.3f}; filled at candle open."
                )
                break
            if c.high >= stop_price:
                exit_mid = stop_price
                exit_ts = c.ts_utc
                exit_reason = "STOP_LOSS"
                stop_fill_note = (
                    f"Candle at {c.ts_jst.strftime('%H:%M')} JST crossed stop {stop_price:.3f}; "
                    "filled at stop level (before exit spread & slippage)."
                )
                break

    pl = calculate_trade_pl(
        side=side,
        notional_usd=notional,
        entry_mid=entry_mid,
        exit_mid=exit_mid,
        spread_pips=settings["spread_pips"],
        slippage_pips=settings["slippage_pips"],
        commission_usd=settings["commission"],
    )

    base.update(pl.to_dict())
    base.update(
        {
            "status": "CLOSED",
            "entry_ts": entry_candle.ts_utc.isoformat(),
            "entry_quote_ts": entry_candle.ts_utc.isoformat(),
            "exit_ts": exit_ts.isoformat(),
            "exit_quote_ts": exit_ts.isoformat(),
            "stop_price": stop_price,
            "exit_reason": exit_reason,
            "stop_fill_note": stop_fill_note,
            "reason": None,
            "bid_at_entry": entry_candle.bid,
            "ask_at_entry": entry_candle.ask,
        }
    )
    return base


def _aggregate_periods(sessions: list[dict], starting_balance: float) -> tuple[list[dict], list[dict]]:
    """Build monthly and yearly performance summaries."""
    monthly_map: dict[str, list[dict]] = defaultdict(list)
    yearly_map: dict[str, list[dict]] = defaultdict(list)
    for s in sessions:
        if s["state"] != "SESSION_COMPLETED":
            continue
        d = s["tokyo_date"]
        monthly_map[d[:7]].append(s)
        yearly_map[d[:4]].append(s)

    def summarize_group(key: str, grp: list[dict]) -> dict:
        trades = [t for s in grp for t in s["trades"] if t.get("status") == "CLOSED"]
        wins = sum(1 for t in trades if float(t["net_pl"]) > 0)
        gross = sum(float(s["gross_pl"]) for s in grp)
        costs = sum(float(s["costs"]) for s in grp)
        net = sum(float(s["net_pl"]) for s in grp)
        base_bal = float(grp[0]["balance_before"]) if grp else starting_balance
        return {
            "period": key,
            "sessions": len(grp),
            "closed_trades": len(trades),
            "wins": wins,
            "win_rate_pct": (wins / len(trades) * 100.0) if trades else None,
            "gross_pl": gross,
            "costs": costs,
            "net_pl": net,
            "return_pct": (net / base_bal * 100.0) if base_bal > 0 else 0.0,
        }

    monthly = [summarize_group(k, sorted(v, key=lambda x: x["tokyo_date"])) for k, v in sorted(monthly_map.items())]
    yearly = [summarize_group(k, sorted(v, key=lambda x: x["tokyo_date"])) for k, v in sorted(yearly_map.items())]
    return monthly, yearly


def _compute_baselines(
    dataset: Dataset,
    settlement_list: list,
    settings: dict[str, float],
) -> dict:
    """Compare strategy against 'Do nothing' and 'Always buy (09:30→10:30)'."""
    start_bal = float(settings["starting_balance"])
    always_buy_bal = start_bal
    always_buy_curve: list[dict] = []
    always_buy_sessions = 0

    for info in settlement_list:
        if info.is_holiday:
            continue
        day_hm = dataset.by_date_hm.get(info.tokyo_date, {})
        day_sorted = dataset.by_date.get(info.tokyo_date, [])
        if T1_ENTRY_HM not in day_hm or T2_EXIT_HM not in day_hm:
            continue
        sched = session_schedule(info.tokyo_date)
        t = _run_single_trade(
            trade_id=1,
            label="Always buy",
            side="LONG",
            day_candles_hm=day_hm,
            day_candles_sorted=day_sorted,
            entry_hm=T1_ENTRY_HM,
            exit_hm=T2_EXIT_HM,
            sched=sched,
            balance_for_sizing=always_buy_bal,
            settings=settings,
        )
        if t["status"] == "CLOSED":
            always_buy_bal += float(t["net_pl"])
            always_buy_sessions += 1
            always_buy_curve.append(
                {
                    "tokyo_date": info.iso_date,
                    "balance_after": always_buy_bal,
                }
            )

    return {
        "do_nothing": {
            "label": "Do nothing (stay in cash)",
            "ending_balance": start_bal,
            "net_pl": 0.0,
            "return_pct": 0.0,
        },
        "always_buy": {
            "label": "Always buy 09:30→10:30 JST",
            "sessions": always_buy_sessions,
            "ending_balance": always_buy_bal,
            "net_pl": always_buy_bal - start_bal,
            "return_pct": ((always_buy_bal - start_bal) / start_bal * 100.0) if start_bal > 0 else 0.0,
            "equity_curve": always_buy_curve,
        },
    }


def _find_breakeven_spread(
    dataset: Dataset,
    settings: dict[str, float],
    holidays_path: Path,
) -> dict:
    """Find the spread (pips) where total net P/L hits $0.00 (holding slippage & commission fixed)."""
    def net_at_spread(spread_pips: float) -> float:
        s = dict(settings)
        s["spread_pips"] = spread_pips
        res = run_backtest(
            dataset=dataset,
            settings=s,
            holidays_path=holidays_path,
            include_analysis=False,
            include_breakeven=False,
            include_baselines=False,
        )
        return float(res["summary"]["total_net_pl"])

    n0 = net_at_spread(0.0)
    if n0 < 0:
        return {
            "value_pips": None,
            "label": "< 0.0 pips (unprofitable even at zero spread)",
            "net_at_zero_spread": n0,
        }
    if abs(n0) < 1e-9:
        return {
            "value_pips": 0.0,
            "label": "0.0 pips",
            "net_at_zero_spread": n0,
        }
    high = 50.0
    nh = net_at_spread(high)
    if nh > 0:
        return {
            "value_pips": None,
            "label": "> 50.0 pips",
            "net_at_zero_spread": n0,
        }
    lo = 0.0
    for _ in range(28):
        mid = (lo + high) / 2.0
        nm = net_at_spread(mid)
        if nm > 0:
            lo = mid
        else:
            high = mid
    be = (lo + high) / 2.0
    return {
        "value_pips": round(be, 2),
        "label": f"{be:.1f} pips",
        "net_at_zero_spread": n0,
    }


def run_backtest(
    dataset: Dataset,
    settings: dict[str, float],
    holidays_path: Path | None = None,
    *,
    t1_exit_hm: tuple[int, int] = T1_EXIT_HM,
    t2_entry_hm: tuple[int, int] = T2_ENTRY_HM,
    stop_loss_pct: float | None = None,
    filter_prior_up: bool = False,
    skip_t2_if_t1_stopped: bool = False,
    include_analysis: bool = True,
    include_breakeven: bool = True,
    include_baselines: bool = True,
) -> dict:
    """Run the strategy over every settlement date covered by dataset."""
    hpath = holidays_path or HOLIDAYS_PATH
    holidays = load_holidays(hpath)
    start_d = dataset.start_date
    end_d = dataset.end_date
    if start_d is None or end_d is None:
        raise ValueError("Dataset contains no candles to backtest.")

    settlement_list = settlement_dates_in_range(start_d, end_d, holidays=holidays)
    balance = float(settings["starting_balance"])
    sessions: list[dict] = []
    skipped_dates: list[dict] = []

    for info in settlement_list:
        d = info.tokyo_date
        sched = session_schedule(d, t1_exit_hm=t1_exit_hm, t2_entry_hm=t2_entry_hm)
        bal_before = balance

        if info.is_holiday:
            sess = {
                "mode": "backtest",
                "tokyo_date": info.iso_date,
                "state": "SESSION_SKIPPED",
                "balance_before": bal_before,
                "balance_after": bal_before,
                "gross_pl": 0.0,
                "costs": 0.0,
                "net_pl": 0.0,
                "schedule": sched,
                "nominal_dates": list(info.nominal_dates),
                "rolled_from_weekend": info.rolled_from_weekend,
                "is_synthetic": dataset.is_synthetic,
                "skip_reason": info.holiday_reason,
                "interrupted": False,
                "warnings": [],
                "trades": [],
                "quality": dataset.quality_by_date.get(info.iso_date),
            }
            sess["report"] = build_session_report(sess)
            sessions.append(sess)
            skipped_dates.append(
                {
                    "tokyo_date": info.iso_date,
                    "reason": info.holiday_reason,
                    "nominal_dates": list(info.nominal_dates),
                }
            )
            continue

        day_hm = dataset.by_date_hm.get(d, {})
        day_sorted = dataset.by_date.get(d, [])
        if not day_sorted:
            reason = "No candles in CSV for this Tokyo settlement date."
            sess = {
                "mode": "backtest",
                "tokyo_date": info.iso_date,
                "state": "SESSION_SKIPPED",
                "balance_before": bal_before,
                "balance_after": bal_before,
                "gross_pl": 0.0,
                "costs": 0.0,
                "net_pl": 0.0,
                "schedule": sched,
                "nominal_dates": list(info.nominal_dates),
                "rolled_from_weekend": info.rolled_from_weekend,
                "is_synthetic": dataset.is_synthetic,
                "skip_reason": reason,
                "interrupted": False,
                "warnings": [],
                "trades": [],
                "quality": {"badge": "poor", "reason": reason},
            }
            sess["report"] = build_session_report(sess)
            sessions.append(sess)
            skipped_dates.append(
                {
                    "tokyo_date": info.iso_date,
                    "reason": reason,
                    "nominal_dates": list(info.nominal_dates),
                }
            )
            continue

        # Variant rule: only buy if 09:00→09:30 rose (strictly uses ONLY 09:00.open & 09:30.open — NO look-ahead!)
        skip_t1_reason = None
        if filter_prior_up:
            c0900 = day_hm.get((9, 0))
            c0930 = day_hm.get(T1_ENTRY_HM)
            if c0900 is None or c0930 is None:
                skip_t1_reason = "Variant filter skipped Trade 1: missing 09:00 or 09:30 JST candle."
            elif c0930.open <= c0900.open:
                skip_t1_reason = (
                    f"Variant filter skipped Trade 1: 09:00→09:30 JST did not rise "
                    f"({c0900.open:.3f} → {c0930.open:.3f})."
                )

        if skip_t1_reason:
            t1 = {
                "id": 1,
                "label": "Trade 1",
                "side": "LONG",
                "status": "MISSED",
                "scheduled_entry_jst": _hm_to_str(T1_ENTRY_HM),
                "scheduled_exit_jst": _hm_to_str(t1_exit_hm),
                "notional_usd": 0.0,
                "gross_pl": 0.0,
                "spread_cost": 0.0,
                "slippage_cost": 0.0,
                "commission": 0.0,
                "total_costs": 0.0,
                "net_pl": 0.0,
                "reason": skip_t1_reason,
            }
        else:
            t1 = _run_single_trade(
                trade_id=1,
                label="Trade 1",
                side="LONG",
                day_candles_hm=day_hm,
                day_candles_sorted=day_sorted,
                entry_hm=T1_ENTRY_HM,
                exit_hm=t1_exit_hm,
                sched=sched,
                balance_for_sizing=bal_before,
                settings=settings,
                stop_loss_pct=stop_loss_pct,
            )

        bal_after_t1 = bal_before + (float(t1["net_pl"]) if t1["status"] == "CLOSED" else 0.0)

        # Variant rule: skip Trade 2 if Trade 1 was stopped out
        t1_was_stopped = t1.get("exit_reason") in ("STOP_LOSS", "STOP_GAP")
        if skip_t2_if_t1_stopped and t1_was_stopped:
            t2 = {
                "id": 2,
                "label": "Trade 2",
                "side": "SHORT",
                "status": "MISSED",
                "scheduled_entry_jst": _hm_to_str(t2_entry_hm),
                "scheduled_exit_jst": _hm_to_str(T2_EXIT_HM),
                "notional_usd": 0.0,
                "gross_pl": 0.0,
                "spread_cost": 0.0,
                "slippage_cost": 0.0,
                "commission": 0.0,
                "total_costs": 0.0,
                "net_pl": 0.0,
                "reason": "Variant rule skipped Trade 2 because Trade 1 was stopped out.",
            }
        else:
            t2 = _run_single_trade(
                trade_id=2,
                label="Trade 2",
                side="SHORT",
                day_candles_hm=day_hm,
                day_candles_sorted=day_sorted,
                entry_hm=t2_entry_hm,
                exit_hm=T2_EXIT_HM,
                sched=sched,
                balance_for_sizing=bal_after_t1,
                settings=settings,
                stop_loss_pct=stop_loss_pct,
            )

        warnings: list[str] = []
        if t1["status"] == "CLOSED" and t2["status"] != "CLOSED":
            warnings.append(f"Trade 2 not executed: {t2.get('reason')}")
        elif t2["status"] == "CLOSED" and t1["status"] != "CLOSED":
            warnings.append(f"Trade 1 not executed: {t1.get('reason')}")

        if t1["status"] != "CLOSED" and t2["status"] != "CLOSED":
            reasons = [r for r in (t1.get("reason"), t2.get("reason")) if r]
            reason = " ".join(reasons) or "No usable candles for 09:30–10:30 JST."
            sess = {
                "mode": "backtest",
                "tokyo_date": info.iso_date,
                "state": "SESSION_SKIPPED",
                "balance_before": bal_before,
                "balance_after": bal_before,
                "gross_pl": 0.0,
                "costs": 0.0,
                "net_pl": 0.0,
                "schedule": sched,
                "nominal_dates": list(info.nominal_dates),
                "rolled_from_weekend": info.rolled_from_weekend,
                "is_synthetic": dataset.is_synthetic,
                "skip_reason": reason,
                "interrupted": False,
                "warnings": warnings,
                "trades": [t1, t2],
                "quality": dataset.quality_by_date.get(info.iso_date),
            }
            sess["report"] = build_session_report(sess)
            sessions.append(sess)
            skipped_dates.append(
                {
                    "tokyo_date": info.iso_date,
                    "reason": reason,
                    "nominal_dates": list(info.nominal_dates),
                }
            )
            continue

        closed = [t for t in (t1, t2) if t["status"] == "CLOSED"]
        gross_pl = sum(float(t["gross_pl"]) for t in closed)
        costs = sum(float(t["total_costs"]) for t in closed)
        net_pl = gross_pl - costs
        balance = bal_before + net_pl

        sess = {
            "mode": "backtest",
            "tokyo_date": info.iso_date,
            "state": "SESSION_COMPLETED",
            "balance_before": bal_before,
            "balance_after": balance,
            "gross_pl": gross_pl,
            "costs": costs,
            "net_pl": net_pl,
            "schedule": sched,
            "nominal_dates": list(info.nominal_dates),
            "rolled_from_weekend": info.rolled_from_weekend,
            "is_synthetic": dataset.is_synthetic,
            "skip_reason": None,
            "interrupted": False,
            "warnings": warnings,
            "trades": [t1, t2],
            "quality": dataset.quality_by_date.get(info.iso_date),
        }
        sess["report"] = build_session_report(sess)
        sessions.append(sess)

    summary = summarize_trades_metrics(sessions, float(settings["starting_balance"]))
    monthly, yearly = _aggregate_periods(sessions, float(settings["starting_balance"]))
    baselines = (
        _compute_baselines(dataset, settlement_list, settings)
        if include_baselines
        else None
    )
    breakeven = (
        _find_breakeven_spread(dataset, settings, hpath)
        if include_breakeven
        else None
    )
    analysis = (
        analyze_sessions(
            sessions,
            starting_balance=float(settings["starting_balance"]),
            source_label=dataset.label,
            is_synthetic=dataset.is_synthetic,
        )
        if include_analysis
        else None
    )

    return {
        "label": dataset.label,
        "source_name": dataset.source_name,
        "input_tz": dataset.input_tz,
        "is_synthetic": dataset.is_synthetic,
        "trust": "provisional" if dataset.is_synthetic else "validated",
        "date_range": {
            "start": start_d.isoformat(),
            "end": end_d.isoformat(),
            "total_candles": len(dataset.candles),
            "total_days": len(dataset.by_date),
            "settlement_dates_considered": len(settlement_list),
        },
        "settings_used": dict(settings),
        "warnings": list(dataset.warnings),
        "summary": summary,
        "monthly": monthly,
        "yearly": yearly,
        "skipped_dates": skipped_dates,
        "baselines": baselines,
        "breakeven_spread": breakeven,
        "analysis": analysis,
        "sessions": sessions,
    }
