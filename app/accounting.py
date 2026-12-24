"""Exact USD/JPY position sizing, fills, stops, and cost reconciliation.

USD/JPY is quoted in JPY per 1 USD (base currency = USD, quote currency = JPY).
With no leverage, `notional_usd = min(balance * notional_fraction, balance)`.
The base position is `notional_usd` USD (equivalent to `notional_jpy / entry_fill`,
where `notional_jpy = notional_usd * entry_fill`).
Every P/L and cost line is converted from JPY back to USD at `exit_fill` so that:

    gross_pl - spread_cost - slippage_cost - commission == net_pl

holds identically.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from app.config import PIP

CENT = Decimal("0.01")


def _d(val: float | int | Decimal) -> Decimal:
    return Decimal(str(val))


def _q2(val: Decimal) -> Decimal:
    return val.quantize(CENT, rounding=ROUND_HALF_UP)


def compute_notional_usd(balance_usd: float, notional_fraction: float) -> float:
    """Unleveraged notional: min(balance * fraction, balance), fraction <= 1."""
    if balance_usd <= 0:
        return 0.0
    frac = max(0.0, min(1.0, float(notional_fraction)))
    return min(float(balance_usd) * frac, float(balance_usd))


def entry_fill_price(
    side: str, mid_price: float, spread_pips: float, slippage_pips: float
) -> float:
    """Long pays half-spread + slippage above mid; short receives half-spread + slippage below."""
    half_spread = _d(spread_pips) * _d(PIP) / Decimal("2")
    slip = _d(slippage_pips) * _d(PIP)
    mid = _d(mid_price)
    if side.upper() == "LONG":
        return float(mid + half_spread + slip)
    if side.upper() == "SHORT":
        return float(mid - half_spread - slip)
    raise ValueError(f"Unknown trade side: {side!r}")


def exit_fill_price(
    side: str, mid_price: float, spread_pips: float, slippage_pips: float
) -> float:
    """Long sells at mid - half-spread - slippage; short covers at mid + half-spread + slippage."""
    half_spread = _d(spread_pips) * _d(PIP) / Decimal("2")
    slip = _d(slippage_pips) * _d(PIP)
    mid = _d(mid_price)
    if side.upper() == "LONG":
        return float(mid - half_spread - slip)
    if side.upper() == "SHORT":
        return float(mid + half_spread + slip)
    raise ValueError(f"Unknown trade side: {side!r}")


def compute_stop_price(side: str, entry_fill: float, stop_loss_pct: float) -> float:
    """Stop loss level relative to entry fill: long below, short above.

    `stop_loss_pct` is in percent (e.g. 0.5 means 0.5%).
    """
    frac = _d(stop_loss_pct) / Decimal("100")
    ef = _d(entry_fill)
    if side.upper() == "LONG":
        return float(ef * (Decimal("1") - frac))
    if side.upper() == "SHORT":
        return float(ef * (Decimal("1") + frac))
    raise ValueError(f"Unknown trade side: {side!r}")


def price_diff_pips(side: str, entry_mid: float, exit_mid: float) -> float:
    """Signed mid-to-mid price move in the trade's direction (pips)."""
    direction = 1.0 if side.upper() == "LONG" else -1.0
    return direction * (exit_mid - entry_mid) / PIP


@dataclass(frozen=True)
class TradePL:
    notional_usd: float
    units: float
    entry_mid: float
    exit_mid: float
    entry_fill: float
    exit_fill: float
    gross_pl: float
    spread_cost: float
    slippage_cost: float
    commission: float
    total_costs: float
    net_pl: float
    return_pct: float
    pips_mid: float
    pips_net: float
    # Cent-rounded reconciliation lines for display consistency
    gross_cents: str
    spread_cents: str
    slippage_cents: str
    commission_cents: str
    net_cents: str

    def to_dict(self) -> dict:
        return {
            "notional_usd": round(self.notional_usd, 6),
            "units": round(self.units, 6),
            "entry_mid": round(self.entry_mid, 6),
            "exit_mid": round(self.exit_mid, 6),
            "entry_fill": round(self.entry_fill, 6),
            "exit_fill": round(self.exit_fill, 6),
            "gross_pl": self.gross_pl,
            "spread_cost": self.spread_cost,
            "slippage_cost": self.slippage_cost,
            "commission": self.commission,
            "total_costs": self.total_costs,
            "net_pl": self.net_pl,
            "return_pct": round(self.return_pct, 4),
            "pips_mid": round(self.pips_mid, 3),
            "pips_net": round(self.pips_net, 3),
            "display_cents": {
                "gross": self.gross_cents,
                "spread": self.spread_cents,
                "slippage": self.slippage_cents,
                "commission": self.commission_cents,
                "net": self.net_cents,
            },
        }


def calculate_trade_pl(
    side: str,
    notional_usd: float,
    entry_mid: float,
    exit_mid: float,
    spread_pips: float,
    slippage_pips: float,
    commission_usd: float,
) -> TradePL:
    """Calculate exact P/L and reconciled cost lines using Decimal arithmetic."""
    side_u = side.upper()
    if side_u not in ("LONG", "SHORT"):
        raise ValueError(f"Unknown trade side: {side!r}")
    if entry_mid <= 0 or exit_mid <= 0:
        raise ValueError("Entry and exit prices must be positive.")

    direction = Decimal("1") if side_u == "LONG" else Decimal("-1")
    notional = _d(notional_usd)
    spread = _d(spread_pips) * _d(PIP)
    slip_per_side = _d(slippage_pips) * _d(PIP)
    half_spread = spread / Decimal("2")
    em = _d(entry_mid)
    xm = _d(exit_mid)
    comm = _d(commission_usd)

    ef = em + direction * (half_spread + slip_per_side)
    xf = xm - direction * (half_spread + slip_per_side)
    if ef <= 0 or xf <= 0:
        raise ValueError("Computed fill price is non-positive.")

    # Base-currency units (USD). Equivalently notional_jpy / entry_fill where
    # notional_jpy = notional_usd * entry_fill.
    units_usd = notional

    # Every JPY term is divided by exit_fill so costs reconcile identically:
    # direction * (xf - ef) = direction * (xm - em) - spread - 2 * slip_per_side
    gross_d = direction * units_usd * (xm - em) / xf
    spread_d = units_usd * spread / xf
    slippage_d = units_usd * (Decimal("2") * slip_per_side) / xf
    total_costs_d = spread_d + slippage_d + comm
    net_d = gross_d - total_costs_d

    # Exact float values keeping Decimal identity tightly coupled
    gross_f = float(gross_d)
    spread_f = float(spread_d)
    slippage_f = float(slippage_d)
    comm_f = float(comm)
    total_costs_f = spread_f + slippage_f + comm_f
    net_f = gross_f - total_costs_f

    # Cent-rounded display breakdown guaranteeing displayed gross - costs == net
    spread_c = _q2(spread_d)
    slip_c = _q2(slippage_d)
    comm_c = _q2(comm)
    net_c = _q2(net_d)
    gross_c = net_c + spread_c + slip_c + comm_c

    ret_pct = float((net_d / notional) * Decimal("100")) if notional > 0 else 0.0
    pips_mid = float(direction * (xm - em) / _d(PIP))
    pips_net = float(direction * (xf - ef) / _d(PIP))

    return TradePL(
        notional_usd=float(notional),
        units=float(units_usd),
        entry_mid=float(em),
        exit_mid=float(xm),
        entry_fill=float(ef),
        exit_fill=float(xf),
        gross_pl=gross_f,
        spread_cost=spread_f,
        slippage_cost=slippage_f,
        commission=comm_f,
        total_costs=total_costs_f,
        net_pl=net_f,
        return_pct=ret_pct,
        pips_mid=pips_mid,
        pips_net=pips_net,
        gross_cents=str(gross_c),
        spread_cents=str(spread_c),
        slippage_cents=str(slip_c),
        commission_cents=str(comm_c),
        net_cents=str(net_c),
    )


def calculate_unrealised_pl(
    side: str,
    notional_usd: float,
    entry_mid: float,
    current_mid: float,
    spread_pips: float,
    slippage_pips: float,
    commission_usd: float,
) -> dict:
    """Mark-to-market unrealised P/L at the current observed quote (hypothetical exit)."""
    pl = calculate_trade_pl(
        side=side,
        notional_usd=notional_usd,
        entry_mid=entry_mid,
        exit_mid=current_mid,
        spread_pips=spread_pips,
        slippage_pips=slippage_pips,
        commission_usd=commission_usd,
    )
    return {
        "current_mid": current_mid,
        "hypothetical_exit_fill": round(pl.exit_fill, 6),
        "gross_pl": pl.gross_pl,
        "total_costs": pl.total_costs,
        "net_pl": pl.net_pl,
        "return_pct": round(pl.return_pct, 4),
        "pips_mid": round(pl.pips_mid, 3),
    }


def summarize_trades_metrics(
    sessions: list[dict], starting_balance: float
) -> dict:
    """Compute portfolio & trade metrics strictly from completed sessions."""
    completed = [s for s in sessions if s.get("state") == "SESSION_COMPLETED"]
    skipped = [s for s in sessions if s.get("state") == "SESSION_SKIPPED"]

    closed_trades: list[dict] = []
    for s in completed:
        for t in s.get("trades", []):
            if t.get("status") == "CLOSED":
                closed_trades.append(t)

    wins = [t for t in closed_trades if float(t.get("net_pl", 0.0)) > 0]
    losses = [t for t in closed_trades if float(t.get("net_pl", 0.0)) < 0]
    gross_wins = sum(float(t["net_pl"]) for t in wins)
    gross_losses = sum(float(t["net_pl"]) for t in losses)  # negative

    total_gross = sum(float(s.get("gross_pl", 0.0)) for s in completed)
    total_costs = sum(float(s.get("costs", 0.0)) for s in completed)
    total_net = sum(float(s.get("net_pl", 0.0)) for s in completed)
    ending_balance = starting_balance + total_net

    win_rate = (len(wins) / len(closed_trades) * 100.0) if closed_trades else None
    if gross_losses < 0:
        profit_factor: float | None = gross_wins / abs(gross_losses)
        profit_factor_infinite = False
    elif gross_wins > 0:
        profit_factor = None
        profit_factor_infinite = True
    else:
        profit_factor = 0.0
        profit_factor_infinite = False

    trade_returns = [
        (float(t["net_pl"]) / float(t["notional_usd"]) * 100.0)
        for t in closed_trades
        if float(t.get("notional_usd", 0.0)) > 0
    ]
    avg_return_pct = (sum(trade_returns) / len(trade_returns)) if trade_returns else None

    # Max drawdown on the session-end balance curve
    peak = float(starting_balance)
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    running = float(starting_balance)
    curve: list[dict] = []
    for s in sorted(completed, key=lambda x: x["tokyo_date"]):
        running = float(starting_balance) + sum(
            float(prev.get("net_pl", 0.0))
            for prev in completed
            if prev["tokyo_date"] <= s["tokyo_date"]
        )
        if running > peak:
            peak = running
        dd_usd = max(0.0, peak - running)
        dd_pct = (dd_usd / peak * 100.0) if peak > 0 else 0.0
        if dd_usd > max_dd_usd:
            max_dd_usd = dd_usd
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
        curve.append(
            {
                "tokyo_date": s["tokyo_date"],
                "balance_before": float(s.get("balance_before", running - float(s.get("net_pl", 0.0)))),
                "balance_after": running,
                "net_pl": float(s.get("net_pl", 0.0)),
                "gross_pl": float(s.get("gross_pl", 0.0)),
                "costs": float(s.get("costs", 0.0)),
                "drawdown_usd": dd_usd,
                "drawdown_pct": dd_pct,
                "peak_balance": peak,
                "t1": s["trades"][0] if len(s.get("trades", [])) > 0 else None,
                "t2": s["trades"][1] if len(s.get("trades", [])) > 1 else None,
            }
        )

    total_return_pct = (
        (total_net / starting_balance * 100.0) if starting_balance > 0 else 0.0
    )

    return {
        "starting_balance": float(starting_balance),
        "ending_balance": ending_balance,
        "total_gross_pl": total_gross,
        "total_costs": total_costs,
        "total_net_pl": total_net,
        "total_return_pct": total_return_pct,
        "completed_sessions": len(completed),
        "skipped_sessions": len(skipped),
        "closed_trades": len(closed_trades),
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "flat_trades": len(closed_trades) - len(wins) - len(losses),
        "win_rate_pct": win_rate,
        "avg_return_pct": avg_return_pct,
        "gross_wins": gross_wins,
        "gross_losses": gross_losses,
        "profit_factor": profit_factor,
        "profit_factor_infinite": profit_factor_infinite,
        "max_drawdown_usd": max_dd_usd,
        "max_drawdown_pct": max_dd_pct,
        "equity_curve": curve,
    }
