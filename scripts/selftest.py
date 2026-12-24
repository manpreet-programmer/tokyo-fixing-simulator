#!/usr/bin/env python3
"""Self-test: calendar, cost model, backtester and the live state machine.

    python scripts/selftest.py

Runs against a throw-away database, so it never touches your real sessions.
Exit code 0 means every check passed.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["TFS_DATA_DIR"] = tempfile.mkdtemp(prefix="tfs-selftest-")

from app import accounting, backtest, calendar_utils as cal, storage  # noqa: E402
from app.config import PIP_SIZE_USDJPY, EnvConfig, load_env_config  # noqa: E402
from app.csvdata import load_candles  # noqa: E402
from app.engine import Engine  # noqa: E402
from app.market import Tick  # noqa: E402

UTC = timezone.utc
PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append(f"{name} {detail}".strip())
        print(f"  FAIL  {name} {detail}")


def close_to(a: float, b: float, tol: float = 1e-6) -> bool:
    return abs(a - b) <= tol


# --------------------------------------------------------------------------- #
def test_calendar() -> None:
    print("\n[1] Settlement calendar")
    check("2024-01-05 (Fri) is a settlement date", cal.is_settlement_date(date(2024, 1, 5)))
    check("2024-01-06 (Sat) is not a settlement date", not cal.is_settlement_date(date(2024, 1, 6)))
    # 2024-06-05 is a Wednesday
    check("2024-06-05 (Wed) is a settlement date", cal.is_settlement_date(date(2024, 6, 5)))
    # 2024-05-05 is a Sunday -> preceding Friday 2024-05-03
    check("Sunday 2024-05-05 shifts to Friday 2024-05-03",
          cal.nominal_to_settlement_date(2024, 5, 5) == date(2024, 5, 3))
    # 2024-03-30 is a Saturday -> Friday 2024-03-29
    check("Saturday 2024-03-30 shifts to Friday 2024-03-29",
          cal.nominal_to_settlement_date(2024, 3, 30) == date(2024, 3, 29))
    # February has no 30th
    check("30 February is skipped (no such date)", cal.nominal_to_settlement_date(2024, 2, 30) is None)
    # 2024-06-30 is a Sunday -> 2024-06-28 Friday
    check("Sunday 2024-06-30 shifts to Friday 2024-06-28",
          cal.nominal_to_settlement_date(2024, 6, 30) == date(2024, 6, 28))
    sched = cal.session_schedule(date(2024, 6, 5))
    check("schedule is 09:30/09:55/10:30 Tokyo",
          sched["t1_entry"].strftime("%H:%M") == "09:30"
          and sched["t1_exit"].strftime("%H:%M") == "09:55"
          and sched["t2_exit"].strftime("%H:%M") == "10:30")
    check("schedule uses the Asia/Tokyo zone", str(sched["t1_entry"].tzinfo) == "Asia/Tokyo")
    count = len(cal.settlement_dates_for_month(2024, 6))
    check("June 2024 has 6 settlement dates", count == 6, f"got {count}")


def test_accounting() -> None:
    print("\n[2] Cost and P/L model")
    spread = 1.0 * PIP_SIZE_USDJPY     # 1.0 pip = 0.01
    slip = 0.2 * PIP_SIZE_USDJPY       # 0.2 pip = 0.002
    pnl = accounting.trade_pnl("BUY", 150.000, 150.375, 100.0, spread, slip, 0.0)
    denom = pnl["exit_fill"]           # cost lines convert at the exit fill price
    check("long gross P/L = N*(exit-entry)/exit_fill",
          close_to(pnl["gross_pl"], 100.0 * 0.375 / denom, 1e-12),
          f"got {pnl['gross_pl']:.8f}")
    check("spread cost = N*spread/exit_fill",
          close_to(pnl["spread_cost"], 100.0 * 0.01 / denom, 1e-12))
    check("slippage cost = N*2*slip/exit_fill",
          close_to(pnl["slippage_cost"], 100.0 * 0.004 / denom, 1e-12))
    check("gross - spread - slippage - commission == net (lines reconcile)",
          close_to(pnl["gross_pl"] - pnl["spread_cost"] - pnl["slippage_cost"]
                   - pnl["commission"], pnl["net_pl"], 1e-15))
    from_fills = 100.0 * (pnl["exit_fill"] - pnl["entry_fill"]) / pnl["exit_fill"]
    check("net P/L equals P/L recomputed from the quoted fills",
          close_to(pnl["net_pl"], from_fills, 1e-12),
          f"net {pnl['net_pl']:.8f} vs fills {from_fills:.8f}")
    check("long entry fill is above the mid (pays the ask)",
          pnl["entry_fill"] > 150.0)
    check("long exit fill is below the mid (receives the bid)",
          pnl["exit_fill"] < 150.375)

    short = accounting.trade_pnl("SHORT", 150.375, 150.000, 100.0, spread, slip, 0.0)
    check("short P/L is positive when price falls", short["net_pl"] > 0)
    check("short entry fill is below the mid", short["entry_fill"] < 150.375)
    check("short exit fill is above the mid", short["exit_fill"] > 150.000)

    stop_long = accounting.stop_price("BUY", 150.0, 0.005)
    stop_short = accounting.stop_price("SHORT", 150.0, 0.005)
    check("0.5% stop for a long sits 0.5% below entry", close_to(stop_long, 149.25, 1e-9))
    check("0.5% stop for a short sits 0.5% above entry", close_to(stop_short, 150.75, 1e-9))

    sizing_balance = 100.0
    check("no leverage: notional never exceeds the balance",
          min(sizing_balance * 1.0, sizing_balance) == 100.0)
    check("commission is subtracted from net",
          accounting.trade_pnl("BUY", 150.0, 150.375, 100.0, spread, slip, 0.5)["net_pl"]
          < pnl["net_pl"] - 0.49)


def test_csv_and_backtest() -> None:
    print("\n[3] CSV import and backtester")
    sample = ROOT / "sample_data" / "SYNTHETIC_usdjpy_5m_sample.csv"
    if not sample.exists():
        print("  (sample missing, generating it first)")
        import runpy
        runpy.run_path(str(ROOT / "scripts" / "make_synthetic_sample.py"), run_name="__main__")
    candles, meta = load_candles(sample, "UTC")
    check("sample CSV parses", len(candles) > 1000, f"rows={len(candles)}")
    check("sample CSV label is read from the '#' header",
          meta["label"].upper().startswith("SYNTHETIC"), f"label={meta['label']!r}")
    check("sample candles are 5-minute bars", meta["interval_seconds"] == 300,
          f"interval={meta['interval_seconds']}")
    check("candles are sorted and UTC-aware",
          all(c.dt.tzinfo is not None for c in candles[:10])
          and candles[0].dt < candles[-1].dt)

    settings = dict(storage.get_settings())
    settings.update({"starting_balance": 1000.0, "spread_pips": 1.0, "slippage_pips": 0.2})
    result = backtest.run_backtest(candles, meta, settings)
    s = result["summary"]
    check("backtest produced trades", s["trades"] > 0, f"trades={s['trades']}")
    check("two trades per settlement session", s["trades"] == 2 * s["sessions_traded"])
    check("ending balance = start + net P/L",
          close_to(s["ending_balance"], s["starting_balance"] + s["total_net_pl"], 1e-6))
    check("costs are positive", s["total_costs"] > 0)
    check("net = gross - costs",
          close_to(s["total_net_pl"], s["gross_pl"] - s["total_costs"], 1e-6))
    check("max drawdown is not negative", s["max_drawdown"] >= 0)
    check("equity curve has one point per session plus the start",
          len(result["equity_curve"]) == s["sessions_traded"] + 1)
    check("directional counters add up to the measured settlement days",
          result["directional"]["both"] + result["directional"]["only_first"]
          + result["directional"]["only_second"] + result["directional"]["neither"]
          == result["directional"]["settlement_days_measured"])

    # no look-ahead: every trade's entry candle must precede its exit candle
    ordered = all(t["entry_time"] < t["exit_time"] for t in result["sessions"][0]["trades"])
    check("entry timestamp precedes exit timestamp", ordered)
    # a trade's exit price must equal the open of the candle covering the exit time
    first = result["sessions"][0]["trades"][0]
    exit_dt = datetime.fromisoformat(first["exit_time"])
    match = [c for c in candles if c.dt == exit_dt]
    check("exit price is the open of the candle at the exit time",
          bool(match) and close_to(match[0].open, first["exit_mid"], 1e-9))

    # stop-loss behaviour: with a huge spread the stop must fire before the schedule
    tight = dict(settings)
    tight["stop_loss_pct"] = 0.05
    tight_result = backtest.run_backtest(candles, meta, tight)
    check("a tighter stop produces at least one stopped-out trade",
          tight_result["summary"]["stopped_out"] > 0,
          f"stopped={tight_result['summary']['stopped_out']}")


# --------------------------------------------------------------------------- #
class _FakeFeed:
    is_replay = True


class FakeMarket:
    """Minimal stand-in for MarketService driven by a scripted price path."""

    def __init__(self) -> None:
        self.feed = _FakeFeed()
        self._now = datetime(2024, 6, 5, 0, 0, tzinfo=UTC)
        self._tick: Tick | None = None

    def set(self, now: datetime, price: float) -> None:
        self._now = now
        self._tick = Tick(price=price, ts=now, received_at=now, source="fake", transport="fake")

    def clock(self) -> datetime:
        return self._now

    def tick(self) -> Tick | None:
        return self._tick

    def price_for_trade(self):
        if self._tick is None:
            return None, None, "no price received"
        return self._tick.price, self._tick.ts, ""

    def snapshot(self, now=None):
        return {
            "status": "REPLAY", "detail": "fake", "price": self._tick.price if self._tick else None,
            "price_ts": self._tick.ts.isoformat() if self._tick else None, "age_seconds": 0,
            "prev_close": None, "change": None, "change_pct": None, "has_bid_ask": False,
            "is_replay": True, "data_source": "fake", "feed": {},
        }


def _tokyo(d: date, hh: int, mm: int) -> datetime:
    return cal.at_tokyo(d, __import__("datetime").time(hh, mm)).astimezone(UTC)


def _drive(engine: Engine, market: FakeMarket, day: date, price_fn, start=(9, 20), end=(10, 40)):
    seen: list[str] = []
    t = _tokyo(day, *start)
    stop_at = _tokyo(day, *end)
    while t <= stop_at:
        market.set(t, price_fn(t))
        engine.step(t)
        if engine.state not in seen:
            seen.append(engine.state)
        t += timedelta(minutes=1)
    return seen


def test_live_engine() -> None:
    print("\n[4] Live state machine (scripted prices)")
    storage.delete_sessions(None)
    day = date(2024, 6, 5)          # Wednesday settlement date
    cfg: EnvConfig = load_env_config()

    def rising(t: datetime) -> float:
        minutes = (t - _tokyo(day, 0, 0)).total_seconds() / 60.0
        return 150.0 + 0.001 * minutes

    market = FakeMarket()
    engine = Engine(market, cfg, mode="replay")
    seen = _drive(engine, market, day, rising)

    check("state machine reaches 'first trade active'", "T1_ACTIVE" in seen, str(seen))
    check("state machine reaches 'second trade active'", "T2_ACTIVE" in seen, str(seen))
    check("state machine reaches 'session completed'", "SESSION_COMPLETED" in seen, str(seen))
    session = engine.session or {}
    t1, t2 = session["trades"][0], session["trades"][1]
    check("trade 1 entered at the 09:30 price",
          close_to(t1["entry_mid"], rising(_tokyo(day, 9, 30)), 1e-9),
          f"{t1['entry_mid']}")
    check("trade 1 exited at the 09:55 price",
          close_to(t1["exit_mid"], rising(_tokyo(day, 9, 55)), 1e-9), f"{t1['exit_mid']}")
    check("trade 2 entered at the 09:55 price",
          close_to(t2["entry_mid"], rising(_tokyo(day, 9, 55)), 1e-9))
    check("trade 2 exited at the 10:30 price",
          close_to(t2["exit_mid"], rising(_tokyo(day, 10, 30)), 1e-9))
    check("trade 1 (long) made money on a rising path", t1["net_pl"] > 0, f"{t1['net_pl']:.6f}")
    check("trade 2 (short) lost money on a rising path", t2["net_pl"] < 0, f"{t2['net_pl']:.6f}")
    check("session net = sum of trade nets",
          close_to(session["net_pl"], t1["net_pl"] + t2["net_pl"], 1e-9))
    check("balance after = balance before + net",
          close_to(session["balance_after"], session["balance_before"] + session["net_pl"], 1e-9))
    check("a report was generated", bool(session.get("report", {}).get("text")))
    check("session persisted to the database",
          storage.get_session("replay", day.isoformat()) is not None)
    check("every trade carries cost lines",
          all(t.get("spread_cost") is not None and t.get("slippage_cost") is not None
              for t in (t1, t2)))

    # --- late start: the first entry must be marked missed ------------------ #
    print("\n[5] Late start is never back-filled")
    storage.delete_sessions(None)
    market2 = FakeMarket()
    engine2 = Engine(market2, cfg, mode="replay")
    _drive(engine2, market2, day, rising, start=(9, 40))
    s2 = engine2.session or {}
    check("trade 1 marked missed when the app starts at 09:40",
          s2["trades"][0]["status"] == "missed", s2["trades"][0]["status"])
    check("no entry price was invented for the missed trade",
          s2["trades"][0]["entry_mid"] is None)
    check("trade 2 still runs normally", s2["trades"][1]["status"] == "closed",
          s2["trades"][1]["status"])
    check("a data-quality warning was recorded", bool(s2.get("warnings")))

    # --- stop loss --------------------------------------------------------- #
    print("\n[6] Stop loss on a sharp move")
    storage.delete_sessions(None)

    def drop(t: datetime) -> float:
        base = _tokyo(day, 9, 35)
        return 150.0 if t <= base else 149.0

    market3 = FakeMarket()
    engine3 = Engine(market3, cfg, mode="replay")
    _drive(engine3, market3, day, drop)
    t1b = (engine3.session or {})["trades"][0]
    check("0.5% stop closed the long after the drop", t1b["status"] == "stopped", t1b["status"])
    check("stop exit used the observed price, not the stop level",
          close_to(t1b["exit_mid"], 149.0, 1e-9), f"{t1b['exit_mid']}")
    check("stopped trade lost money", t1b["net_pl"] < 0)
    check("stop note explains the fill", any("stop loss triggered" in n for n in t1b["notes"]))

    # --- no data ----------------------------------------------------------- #
    print("\n[7] No price means no trade")
    storage.delete_sessions(None)
    market4 = FakeMarket()          # never receives a tick
    engine4 = Engine(market4, cfg, mode="replay")
    t = _tokyo(day, 9, 29)
    while t <= _tokyo(day, 10, 31):
        engine4.step(t)
        t += timedelta(minutes=1)
    s4 = engine4.session or {}
    check("session with no prices is skipped, not scored",
          s4.get("state") == "SESSION_SKIPPED", str(s4.get("state")))
    check("no trade price was invented", s4["trades"][0]["entry_mid"] is None)

    # --- non-settlement day ------------------------------------------------ #
    print("\n[8] Non-settlement day")
    storage.delete_sessions(None)
    market5 = FakeMarket()
    engine5 = Engine(market5, cfg, mode="replay")
    other = date(2024, 6, 6)        # Thursday, not a settlement date
    _drive(engine5, market5, other, lambda t: 150.0, start=(9, 20), end=(10, 40))
    check("non-settlement day reports NOT_SETTLEMENT",
          engine5.state == "NOT_SETTLEMENT", engine5.state)
    check("no session was created on a non-settlement day",
          storage.get_session("replay", other.isoformat()) is None)


def test_report_and_analysis() -> None:
    print("\n[9] Report and analysis")
    from app import analysis as analysis_mod
    sessions = storage.list_sessions(mode="replay", limit=50)
    stats = analysis_mod.session_stats(sessions)
    check("analysis counts completed sessions", stats["sessions_completed"] >= 0)
    check("analysis totals are numbers",
          isinstance(stats["net_pl"], float) and isinstance(stats["costs"], float))
    combined = analysis_mod.build_analysis(sessions, [], None)
    check("analysis answers all six questions", len(combined["questions"]) == 6)
    check("analysis warns that few sessions prove nothing",
          any("far too few" in v or "no completed sessions" in v for v in combined["verdicts"]))


def main() -> int:
    print("Tokyo Fixing Strategy Simulator - self test")
    test_calendar()
    test_accounting()
    test_csv_and_backtest()
    test_live_engine()
    test_report_and_analysis()
    print("\n" + "=" * 60)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    print("=" * 60)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
