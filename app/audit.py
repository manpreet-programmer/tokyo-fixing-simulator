"""Blindfold audit (feature 1): what the engine had at 09:30, and nothing more.

The payload is built in two halves. `before` holds only data at or before the
decision time; `after` is empty unless the caller asked to reveal the future.
The selftest asserts that no row in `before` carries a timestamp after the
decision time and that `after` stays empty while `revealed` is false.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, time
from typing import Any

from . import calendar_utils as cal
from .csvdata import Candle

WINDOW_START_MIN = 9 * 60 + 20
WINDOW_END_MIN = 10 * 60 + 40


def _covering(times: list[datetime], candles: list[Candle], when: datetime,
              interval_seconds: float) -> int | None:
    idx = bisect_right(times, when) - 1
    if idx < 0:
        return None
    if (when - candles[idx].dt).total_seconds() < max(interval_seconds, 1.0):
        return idx
    return None


def _row(c: Candle, note: str = "") -> dict[str, Any]:
    return {
        "ts": c.dt.astimezone(cal.TOKYO).isoformat(),
        "ts_utc": c.dt.isoformat(),
        "open": c.open,
        "high": c.high,
        "low": c.low,
        "close": c.close,
        "note": note,
    }


def build_backtest_audit(candles: list[Candle], interval_seconds: float, date_str: str,
                         reveal: bool = False,
                         session: dict[str, Any] | None = None) -> dict[str, Any]:
    """Audit one settlement day of a backtest run."""
    day = [c for c in candles if c.dt.astimezone(cal.TOKYO).date().isoformat() == date_str]
    if not day:
        raise ValueError(f"No candles for {date_str} in this dataset.")
    day.sort(key=lambda c: c.dt)
    times = [c.dt.astimezone(cal.TOKYO) for c in day]
    d = datetime.fromisoformat(date_str).date()
    interval = float(interval_seconds or 0) or 300.0

    decision_at = cal.at_tokyo(d, time(9, 30))
    i930 = _covering(times, day, decision_at, interval)
    if i930 is None:
        raise ValueError(f"No candle covers 09:30 Tokyo on {date_str}.")

    i0900 = _covering(times, day, cal.at_tokyo(d, time(9, 0)), interval)
    start = i0900 if i0900 is not None else 0

    before = [_row(day[i]) for i in range(start, i930 + 1)]
    decision_candle = day[i930]

    after_all = [c for c in day if c.dt > decision_candle.dt
                 and c.dt.astimezone(cal.TOKYO).hour * 60 + c.dt.astimezone(cal.TOKYO).minute
                 <= WINDOW_END_MIN]
    after = [_row(c) for c in after_all] if reveal else []

    trade = None
    if session:
        for t in session.get("trades", []):
            if t.get("label") == "T1":
                trade = t
                break

    decision = {
        "ts": decision_at.isoformat(),
        "price": decision_candle.open,
        "basis": "open of the candle covering 09:30 Asia/Tokyo",
        "candle_ts": decision_candle.dt.isoformat(),
        "direction": "BUY",
    }
    if trade:
        decision.update({
            "entry_price_used": trade.get("entry_mid"),
            "stop_price": trade.get("stop_price"),
            "notional_usd": trade.get("notional_usd"),
            "trade_status": trade.get("status"),
        })

    notes = [
        "Rows above are the candles the engine could see at 09:30:00 Tokyo: 09:00 through the 09:30 candle.",
        "The entry price is the open of the 09:30 candle. No later candle was read to make the decision.",
    ]
    if not reveal:
        notes.append(
            f"{len(after_all)} candle(s) after 09:30:00 are hidden. Press 'Reveal the future' to show them."
        )

    return {
        "source": "backtest",
        "date": date_str,
        "decision_time": decision_at.isoformat(),
        "revealed": bool(reveal),
        "basis": decision["basis"],
        "before": before,
        "decision": decision,
        "after": after,
        "after_count": len(after_all),
        "notes": notes,
    }


def build_session_audit(session: dict[str, Any], ticks: list[dict[str, Any]],
                        reveal: bool = False) -> dict[str, Any]:
    """Audit a live or replay session from its recorded tick tape."""
    date_str = session.get("tokyo_date", "")
    d = datetime.fromisoformat(date_str).date()
    decision_at = cal.at_tokyo(d, time(9, 30))
    decision_ts = decision_at.timestamp()

    before_rows: list[dict[str, Any]] = []
    after_rows: list[dict[str, Any]] = []
    for t in ticks:
        ts = datetime.fromisoformat(t["ts"])
        row = {"ts": ts.astimezone(cal.TOKYO).isoformat(), "ts_utc": ts.isoformat(),
               "price": t["price"], "source": t.get("source") or ""}
        if ts.timestamp() <= decision_ts:
            before_rows.append(row)
        else:
            after_rows.append(row)

    trade = None
    for t in session.get("trades", []):
        if t.get("label") == "T1":
            trade = t
            break

    decision: dict[str, Any] = {"ts": decision_at.isoformat(), "basis": "first tick at or before 09:30 Tokyo"}
    if trade and trade.get("actual_entry"):
        decision.update({
            "price": trade.get("entry_mid"),
            "entry_price_used": trade.get("entry_mid"),
            "entry_ts": trade.get("actual_entry"),
            "stop_price": trade.get("stop_price"),
            "notional_usd": trade.get("notional_usd"),
            "trade_status": trade.get("status"),
        })
    elif before_rows:
        decision["price"] = before_rows[-1]["price"]

    notes = []
    if not ticks:
        notes.append(
            "No tick tape was recorded for this session (recording starts with this version). "
            "Only the stored decision points are shown."
        )
    else:
        notes.append(
            "Rows are the ticks the engine actually received; the last one at or before 09:30:00 is the "
            "price it used for the entry."
        )
    if not reveal:
        notes.append(f"{len(after_rows)} tick(s) after 09:30:00 are hidden. Press 'Reveal the future' to show them.")

    return {
        "source": session.get("mode", "live"),
        "date": date_str,
        "decision_time": decision_at.isoformat(),
        "revealed": bool(reveal),
        "basis": decision.get("basis", ""),
        "before": before_rows,
        "decision": decision,
        "after": after_rows if reveal else [],
        "after_count": len(after_rows),
        "notes": notes,
    }
