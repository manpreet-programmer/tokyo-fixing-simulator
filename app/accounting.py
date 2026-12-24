"""Shared cost and P/L model, used by both the live engine and the backtester.

Position sizing ("USD notional", no leverage):

    notional_usd = min(balance * notional_fraction, balance)

USD/JPY is quoted as JPY per 1 USD, so a USD notional of N means N units of USD.
Profit in JPY is N * (exit - entry) and is converted to USD at the exit price.

Fill prices include the spread and the slippage assumption:

    long : entry fill = mid + spread/2 + slippage,  exit fill = mid - spread/2 - slippage
    short: entry fill = mid - spread/2 - slippage,  exit fill = mid + spread/2 + slippage

Cost lines are separated out so the dashboard can show each one, and the exit
*fill* price is used as the conversion denominator. That choice makes the
reported lines reconcile exactly:

    gross_pl - spread_cost - slippage_cost - commission == net_pl
    net_pl == N * (exit_fill - entry_fill) / exit_fill        (long, and the
                                                              mirror for short)

so a user who recomputes P/L from the quoted fills gets the same number.
"""
from __future__ import annotations

from typing import Any

BUY = "BUY"
SHORT = "SHORT"


def entry_fill_price(direction: str, mid: float, spread_px: float, slip_px: float) -> float:
    half = spread_px / 2.0
    return mid + half + slip_px if direction == BUY else mid - half - slip_px


def exit_fill_price(direction: str, mid: float, spread_px: float, slip_px: float) -> float:
    half = spread_px / 2.0
    return mid - half - slip_px if direction == BUY else mid + half + slip_px


def stop_price(direction: str, entry_fill: float, stop_pct: float) -> float:
    return entry_fill * (1 - stop_pct) if direction == BUY else entry_fill * (1 + stop_pct)


def trade_pnl(direction: str, entry_mid: float, exit_mid: float, notional_usd: float,
              spread_px: float, slip_px: float, commission: float) -> dict[str, Any]:
    if exit_mid <= 0:
        raise ValueError("exit price must be positive")
    entry_fill = entry_fill_price(direction, entry_mid, spread_px, slip_px)
    exit_fill = exit_fill_price(direction, exit_mid, spread_px, slip_px)
    denom = exit_fill if exit_fill > 0 else exit_mid

    if direction == BUY:
        gross = notional_usd * (exit_mid - entry_mid) / denom
    else:
        gross = notional_usd * (entry_mid - exit_mid) / denom
    spread_cost = notional_usd * spread_px / denom
    slippage_cost = notional_usd * 2.0 * slip_px / denom
    net = gross - spread_cost - slippage_cost - commission
    return {
        "gross_pl": gross,
        "spread_cost": spread_cost,
        "slippage_cost": slippage_cost,
        "commission": commission,
        "net_pl": net,
        "entry_fill": entry_fill,
        "exit_fill": exit_fill,
        "total_costs": spread_cost + slippage_cost + commission,
    }
