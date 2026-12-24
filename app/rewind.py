"""Tick-tape rewind (feature 9): turn a recorded day back into a timeline.

Ticks come from the `ticks` table. Decisions come from the stored session, so
what the Rewind tab shows is exactly what the engine did that day - it is a
recording, never a re-simulation and never live.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any


def _decision(ts: str | None, kind: str, label: str, price: float | None,
              detail: str = "", tone: str = "neutral") -> dict[str, Any] | None:
    if not ts:
        return None
    return {"ts": ts, "kind": kind, "label": label, "price": price,
            "detail": detail, "tone": tone}


def build_rewind(mode: str, date_str: str, ticks: list[dict[str, Any]],
                 session: dict[str, Any] | None) -> dict[str, Any]:
    decisions: list[dict[str, Any]] = []
    session_view: dict[str, Any] = {}
    if session:
        session_view = {
            "state": session.get("state"),
            "net_pl": session.get("net_pl"),
            "balance_before": session.get("balance_before"),
            "balance_after": session.get("balance_after"),
            "warnings": session.get("warnings", []),
        }
        for trade in session.get("trades", []):
            label = f"{trade.get('label')} {trade.get('direction')}"
            status = trade.get("status")
            if trade.get("actual_entry"):
                decisions.append(_decision(
                    trade.get("actual_entry"), "entry", f"{label} entered",
                    trade.get("entry_mid"),
                    f"stop {trade.get('stop_price', 0):.3f} - notional {trade.get('notional_usd', 0):.2f} USD",
                    "entry"))
            if trade.get("actual_exit"):
                decisions.append(_decision(
                    trade.get("actual_exit"), "exit",
                    f"{label} exited ({trade.get('exit_reason')})",
                    trade.get("exit_mid"),
                    f"net {trade.get('net_pl', 0):+.4f} USD",
                    "exit" if (trade.get("net_pl") or 0) >= 0 else "exit-down"))
            if status in ("missed", "no_data"):
                decisions.append(_decision(
                    trade.get("scheduled_entry"), "missed", f"{label} missed",
                    None, " ".join(trade.get("notes") or []), "missed"))
        if session.get("closed_at"):
            decisions.append(_decision(session.get("closed_at"), "complete", "Session completed",
                                       None, f"net {session.get('net_pl', 0):+.4f} USD", "complete"))

    decisions = [d for d in decisions if d]
    decisions.sort(key=lambda d: d["ts"])

    return {
        "mode": mode,
        "tokyo_date": date_str,
        "label": "recorded, not live",
        "ticks": ticks,
        "tick_count": len(ticks),
        "decisions": decisions,
        "session": session_view,
        "first_ts": ticks[0]["ts"] if ticks else None,
        "last_ts": ticks[-1]["ts"] if ticks else None,
        "note": (
            "This is a recording of the ticks the engine received and the decisions it made. "
            "It is not a new simulation and not live market data."
        ),
    }
