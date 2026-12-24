"""Session research report (section 11 of the specification).

The report only ever describes prices that were actually recorded. It never
claims that one session proves the strategy works.
"""
from __future__ import annotations

from typing import Any

TOKYO_T1 = "09:30 to 09:55"
TOKYO_T2 = "09:55 to 10:30"


def _fmt(value: float | None, digits: int = 2, suffix: str = "") -> str:
    if value is None:
        return "n/a"
    return f"{value:,.{digits}f}{suffix}"


def _describe_trade(trade: dict[str, Any], window: str) -> list[str]:
    label = trade["label"]
    direction = "BUY" if trade["direction"] == "BUY" else "SHORT"
    lines: list[str] = []
    status = trade["status"]
    if status in ("missed", "no_data"):
        lines.append(
            f"{label} ({direction}, {window} Tokyo): not taken - {trade.get('exit_reason') or status}. "
            + " ".join(trade.get("notes") or [])
        )
        return lines
    lines.append(
        f"{label} ({direction}, {window} Tokyo): entered at {_fmt(trade['entry_mid'], 3)} and exited at "
        f"{_fmt(trade['exit_mid'], 3)} (reason: {trade.get('exit_reason')})."
    )
    lines.append(
        f"Notional {_fmt(trade['notional_usd'])} USD, gross {_fmt(trade['gross_pl'], 4)} USD, "
        f"spread {_fmt(trade['spread_cost'], 4)}, slippage {_fmt(trade['slippage_cost'], 4)}, "
        f"commission {_fmt(trade['commission'], 4)}, net {_fmt(trade['net_pl'], 4)} USD."
    )
    return lines


def build_session_report(session: dict[str, Any]) -> dict[str, Any]:
    trades = session.get("trades") or []
    t1 = trades[0] if len(trades) > 0 else {}
    t2 = trades[1] if len(trades) > 1 else {}
    paragraphs: list[str] = []

    date = session.get("tokyo_date", "")
    mode_note = (
        " This session used replayed historical prices, not live market prices."
        if session.get("mode") == "replay" else ""
    )
    paragraphs.append(
        f"Session {date} (Asia/Tokyo).{mode_note} "
        f"Virtual balance before the session: {_fmt(session.get('balance_before'))} USD."
    )

    paragraphs.extend(_describe_trade(t1, TOKYO_T1) if t1 else [])
    paragraphs.extend(_describe_trade(t2, TOKYO_T2) if t2 else [])

    # --- did the expected movements happen? ------------------------------ #
    up1 = down2 = None
    if t1.get("entry_mid") and t1.get("exit_mid"):
        up1 = float(t1["exit_mid"]) > float(t1["entry_mid"])
    if t2.get("entry_mid") and t2.get("exit_mid"):
        down2 = float(t2["exit_mid"]) < float(t2["entry_mid"])

    if up1 is None:
        paragraphs.append("Expected movement 1 (USD/JPY rising between 09:30 and 09:55) could not be measured.")
    else:
        paragraphs.append(
            f"Expected movement 1 - USD/JPY rising between 09:30 and 09:55: "
            f"{'occurred' if up1 else 'did not occur'} "
            f"({_fmt(t1['entry_mid'], 3)} -> {_fmt(t1['exit_mid'], 3)})."
        )
    if down2 is None:
        paragraphs.append("Expected movement 2 (USD/JPY falling between 09:55 and 10:30) could not be measured.")
    else:
        paragraphs.append(
            f"Expected movement 2 - USD/JPY falling between 09:55 and 10:30: "
            f"{'occurred' if down2 else 'did not occur'} "
            f"({_fmt(t2['entry_mid'], 3)} -> {_fmt(t2['exit_mid'], 3)})."
        )

    gross = session.get("gross_pl") or 0.0
    costs = session.get("costs") or 0.0
    net = session.get("net_pl") or 0.0
    verdict = "gain" if net > 0 else ("loss" if net < 0 else "no change")
    paragraphs.append(
        f"Virtual result: gross {_fmt(gross, 4)} USD, estimated costs {_fmt(costs, 4)} USD, "
        f"net {_fmt(net, 4)} USD ({verdict}). Balance after: {_fmt(session.get('balance_after'))} USD."
    )

    # --- hypothesis ------------------------------------------------------ #
    measured = [v for v in (up1, down2) if v is not None]
    if not measured:
        support = "not testable - no usable prices were recorded for this session"
    elif all(measured):
        support = "supported for this session (both expected movements occurred)"
    elif any(measured):
        support = "partly supported for this session (only one of the two movements occurred)"
    else:
        support = "not supported for this session (neither expected movement occurred)"
    paragraphs.append(f"Hypothesis: {support}.")

    if net <= 0 < gross:
        paragraphs.append(
            "Note: the trades were directionally right before costs but lost money after estimated "
            "spread, slippage and commission."
        )

    paragraphs.append(
        "One session is not evidence. A single outcome, good or bad, says nothing about whether the "
        "pattern repeats; that needs many sessions and the analysis page."
    )
    if session.get("warnings"):
        paragraphs.append("Data-quality notes: " + " ".join(session["warnings"]))

    return {
        "headline": f"{date}: net {_fmt(net, 4)} USD ({verdict})",
        "hypothesis": support,
        "movement_1_occurred": up1,
        "movement_2_occurred": down2,
        "paragraphs": paragraphs,
        "text": "\n\n".join(paragraphs),
    }
