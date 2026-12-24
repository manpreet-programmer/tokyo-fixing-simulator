"""Blindfold audit: reveals strictly nothing past 09:30:00 JST until requested."""

from __future__ import annotations

from datetime import date, time
from pathlib import Path

from app.accounting import compute_notional_usd, compute_stop_price, entry_fill_price
from app.backtest import run_backtest
from app.config import HOLIDAYS_PATH, IST, JST, T1_ENTRY_HM, T2_EXIT_HM, UTC
from app.csvdata import Dataset


def list_auditable_dates(dataset: Dataset) -> list[dict]:
    """List settlement dates in the dataset that contain at least the 09:30 JST candle."""
    from app.calendar_utils import load_holidays, settlement_dates_in_range

    if not dataset.start_date or not dataset.end_date:
        return []
    holidays = load_holidays(HOLIDAYS_PATH)
    out = []
    for info in settlement_dates_in_range(dataset.start_date, dataset.end_date, holidays=holidays):
        day_hm = dataset.by_date_hm.get(info.tokyo_date, {})
        has_0930 = T1_ENTRY_HM in day_hm
        out.append(
            {
                "tokyo_date": info.iso_date,
                "is_holiday": info.is_holiday,
                "has_0930": has_0930,
                "quality": dataset.quality_by_date.get(info.iso_date, {}).get("badge", "poor"),
            }
        )
    return out


def build_blindfold_audit(
    dataset: Dataset,
    tokyo_date_str: str,
    settings: dict[str, float],
    reveal: bool = False,
    holidays_path: Path | None = None,
) -> dict:
    """Return moment-by-moment audit view for a single settlement date.

    When reveal=False, NO candle after 09:30:00 JST is included in the response,
    and even for the 09:30 candle itself only its OPEN price is exposed (not H/L/C!).
    """
    try:
        target_d = date.fromisoformat(tokyo_date_str)
    except ValueError as exc:
        raise ValueError(f"Invalid date '{tokyo_date_str}'. Use YYYY-MM-DD.") from exc

    day_candles = dataset.by_date.get(target_d, [])
    if not day_candles:
        raise ValueError(f"No candles found in '{dataset.label}' for {tokyo_date_str}.")

    decision_time = time(T1_ENTRY_HM[0], T1_ENTRY_HM[1], 0)
    visible_start = time(9, 0, 0)
    end_time = time(T2_EXIT_HM[0], T2_EXIT_HM[1], 0)

    seen_before_decision = []
    decision_candle = None

    for c in day_candles:
        t = c.ts_jst.time()
        if t < visible_start:
            continue
        if t < decision_time:
            seen_before_decision.append(
                {
                    "ts_utc": c.ts_utc.isoformat(),
                    "hm_jst": c.ts_jst.strftime("%H:%M:%S"),
                    "hm_ist": c.ts_jst.astimezone(IST).strftime("%H:%M:%S"),
                    "hm_utc": c.ts_utc.astimezone(UTC).strftime("%H:%M:%S"),
                    "open": c.open,
                    "high": c.high,
                    "low": c.low,
                    "close": c.close,
                    "bid": c.bid,
                    "ask": c.ask,
                    "note": "Completed before 09:30:00 JST",
                }
            )
        elif t == decision_time:
            decision_candle = c
        elif t > decision_time:
            # Strictly ignored when reveal=False
            continue

    decision_entry = None
    if decision_candle is not None:
        ef = entry_fill_price(
            "LONG",
            decision_candle.open,
            settings["spread_pips"],
            settings["slippage_pips"],
        )
        stop = compute_stop_price("LONG", ef, settings["stop_loss_pct"])
        notional = compute_notional_usd(
            settings["starting_balance"], settings["notional_fraction"]
        )
        # Note: at 09:30:00 exact decision instant, only OPEN is known — never expose H/L/C of 09:30 bar while blindfolded!
        decision_entry = {
            "ts_utc": decision_candle.ts_utc.isoformat(),
            "hm_jst": decision_candle.ts_jst.strftime("%H:%M:%S"),
            "hm_ist": decision_candle.ts_jst.astimezone(IST).strftime("%H:%M:%S"),
            "hm_utc": decision_candle.ts_utc.astimezone(UTC).strftime("%H:%M:%S"),
            "entry_mid_open": decision_candle.open,
            "entry_fill": ef,
            "stop_price": stop,
            "notional_usd": notional,
            "bid": decision_candle.bid,
            "ask": decision_candle.ask,
            "explanation": (
                "At 09:30:00 JST the engine sees only the opening quote of the 09:30 candle "
                "(high, low, and close of that bar happen after 09:30:00 and remain hidden)."
            ),
        }

    payload: dict = {
        "tokyo_date": tokyo_date_str,
        "dataset_label": dataset.label,
        "is_synthetic": dataset.is_synthetic,
        "trust": "provisional" if dataset.is_synthetic else "validated",
        "decision_cutoff_jst": "09:30:00",
        "revealed": reveal,
        "candles_before_decision": seen_before_decision,
        "decision_quote": decision_entry,
        "hidden_notice": (
            "Everything after 09:30:00 JST is withheld behind the blindfold."
            if not reveal
            else "Future candles revealed for post-hoc verification."
        ),
    }

    if reveal:
        future_candles = []
        for c in day_candles:
            t = c.ts_jst.time()
            if decision_time <= t <= end_time:
                future_candles.append(
                    {
                        "ts_utc": c.ts_utc.isoformat(),
                        "hm_jst": c.ts_jst.strftime("%H:%M:%S"),
                        "hm_ist": c.ts_jst.astimezone(IST).strftime("%H:%M:%S"),
                        "hm_utc": c.ts_utc.astimezone(UTC).strftime("%H:%M:%S"),
                        "open": c.open,
                        "high": c.high,
                        "low": c.low,
                        "close": c.close,
                        "bid": c.bid,
                        "ask": c.ask,
                        "is_exit_candle": t in (time(9, 55), time(10, 30)),
                        "note": (
                            "Exit candle contributes only its open"
                            if t in (time(9, 55), time(10, 30))
                            else (
                                "Entry bar (low checked after open)"
                                if t == decision_time
                                else "Interior bar (stop check)"
                            )
                        ),
                    }
                )
        bt = run_backtest(
            dataset=dataset,
            settings=settings,
            holidays_path=holidays_path or HOLIDAYS_PATH,
            include_analysis=False,
            include_breakeven=False,
            include_baselines=False,
        )
        session_match = next(
            (s for s in bt["sessions"] if s["tokyo_date"] == tokyo_date_str), None
        )
        payload["future_candles"] = future_candles
        payload["session_outcome"] = session_match

    return payload
