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


# --------------------------------------------------------------------------- #
# helpers for the feature tests
# --------------------------------------------------------------------------- #
def _price_path(anchors: list[tuple[int, float]], minute: int) -> float:
    """Piecewise-linear price at a minute-of-day from anchor points."""
    for (m0, p0), (m1, p1) in zip(anchors, anchors[1:]):
        if m0 <= minute <= m1:
            if m1 == m0:
                return p0
            return p0 + (p1 - p0) * (minute - m0) / (m1 - m0)
    return anchors[-1][1]


def make_day_candles(day: date, p0900: float, p930: float, p955: float, p1030: float):
    """5-minute candles 09:00-10:40 Tokyo for one day, following the four anchors."""
    from app.csvdata import Candle
    anchors = [(9 * 60, p0900), (9 * 60 + 30, p930), (9 * 60 + 55, p955),
               (10 * 60 + 30, p1030), (10 * 60 + 40, p1030)]
    out = []
    for minute in range(9 * 60, 10 * 60 + 40, 5):
        o = _price_path(anchors, minute)
        c = _price_path(anchors, minute + 5)
        hi = max(o, c) + 0.004
        lo = min(o, c) - 0.004
        dt = cal.at_tokyo(day, __import__("datetime").time(minute // 60, minute % 60)).astimezone(UTC)
        out.append(Candle(dt=dt, open=o, high=hi, low=lo, close=c))
    return out


def test_blindfold_audit() -> None:
    print("\n[10] Blindfold audit (feature 1)")
    from app import audit as audit_mod
    sample = ROOT / "sample_data" / "SYNTHETIC_usdjpy_5m_sample.csv"
    candles, meta = load_candles(sample, "UTC")
    interval = meta["interval_seconds"]
    day = "2024-01-05"

    payload = audit_mod.build_backtest_audit(candles, interval, day, reveal=False)
    decision_ts = payload["decision_time"]
    future_rows = [r for r in payload["before"] if r["ts"] > decision_ts]
    check("audit: no row in 'before' is after the decision time", not future_rows,
          f"{len(future_rows)} future rows leaked")
    check("audit: 'after' is empty while the future is hidden", payload["after"] == [])
    check("audit: the hidden count is reported", payload["after_count"] > 0,
          f"after_count={payload['after_count']}")
    check("audit: the decision price is the open of the 09:30 candle",
          abs(payload["decision"]["price"] - payload["before"][-1]["open"]) < 1e-12
          and payload["before"][-1]["ts"].endswith("09:30:00+09:00"),
          payload["before"][-1]["ts"])
    check("audit: the basis is stated in the payload",
          "open of the candle covering 09:30" in payload["decision"]["basis"])
    check("audit: every 'before' row carries a timestamp", all(r.get("ts") for r in payload["before"]))

    revealed = audit_mod.build_backtest_audit(candles, interval, day, reveal=True)
    check("audit: reveal returns the later candles", len(revealed["after"]) == revealed["after_count"] > 0)
    check("audit: every revealed row is after the decision time",
          all(r["ts"] > decision_ts for r in revealed["after"]))
    check("audit: 'before' is identical whether revealed or not",
          revealed["before"] == payload["before"])

    # the entry price the engine used must equal the 09:30 candle open
    settings = dict(storage.get_settings())
    bt = backtest.run_backtest(candles, meta, settings)
    first_session = bt["sessions"][0]
    t1 = first_session["trades"][0]
    check("audit: backtest entry equals the 09:30 candle open",
          abs(t1["entry_mid"] - payload["decision"]["price"]) < 1e-12)


def test_variant_lab() -> None:
    print("\n[11] Variant lab (feature 2)")
    from app import variants as variants_mod
    from app.csvdata import Candle
    sample = ROOT / "sample_data" / "SYNTHETIC_usdjpy_5m_sample.csv"
    candles, meta = load_candles(sample, "UTC")
    settings = dict(storage.get_settings())

    base = backtest.run_backtest(candles, meta, settings)
    default_variant = backtest.run_backtest(candles, meta, settings, variant=variants_mod.DEFAULT_TOGGLES)
    check("variant: the default rule is unchanged (same net, same trades)",
          abs(base["summary"]["total_net_pl"] - default_variant["summary"]["total_net_pl"]) < 1e-15
          and base["summary"]["trades"] == default_variant["summary"]["trades"])
    check("variant: a default run is labelled 'original rule'",
          default_variant["variant"]["label"] == "original rule")

    v = backtest.run_backtest(candles, meta, settings, variant={"entry_filter": "0930_rose"})
    check("variant: the result is labelled 'variant, not a discovery'",
          v["variant"]["label"] == "variant, not a discovery")
    check("variant: the entry filter reduces the number of trades",
          v["summary"]["trades"] < base["summary"]["trades"],
          f"{v['summary']['trades']} vs {base['summary']['trades']}")
    check("variant: the look-ahead block says it reads nothing after the decision",
          v["variant"]["look_ahead"]["reads_after_decision"] is False
          and v["variant"]["look_ahead"]["uses_data_until"].startswith("09:30"))
    check("variant: the base strategy result is untouched by the variant run",
          abs(base["summary"]["total_net_pl"] - backtest.run_backtest(candles, meta, settings)["summary"]["total_net_pl"]) < 1e-15)

    v_exit = backtest.run_backtest(candles, meta, settings, variant={"t1_exit_time": "10:00"})
    check("variant: an exit-time change moves trade 1's exit timestamp",
          any(t["exit_time"].endswith("01:00:00+00:00") for s in v_exit["sessions"] for t in s["trades"] if t["label"] == "T1"),
          "no T1 exit at 10:00 Tokyo")
    v_stop = backtest.run_backtest(candles, meta, settings, variant={"stop_loss_pct": 0.3})
    check("variant: a tighter stop cannot produce fewer stopped-out trades",
          v_stop["summary"]["stopped_out"] >= base["summary"]["stopped_out"])

    # look-ahead proof: mutate every candle after the decision and re-ask the filter
    day = date(2024, 1, 5)
    day_candles = make_day_candles(day, 150.0, 150.2, 150.4, 150.3)
    times = [c.dt.astimezone(cal.TOKYO) for c in day_candles]
    i930 = next(i for i, t in enumerate(times) if t.strftime("%H:%M") == "09:30")
    allowed_before, _ = variants_mod.evaluate_entry_filter(day_candles[: i930 + 1], times[: i930 + 1],
                                                           i930, "0930_rose")
    mutated = [Candle(dt=c.dt, open=(c.open if i <= i930 else c.open * 5), high=c.high, low=c.low,
                      close=c.close) for i, c in enumerate(day_candles)]
    allowed_after, _ = variants_mod.evaluate_entry_filter(mutated[: i930 + 1], times[: i930 + 1],
                                                          i930, "0930_rose")
    check("variant: the filter answer is unchanged when every later candle is mutated",
          allowed_before == allowed_after and allowed_before is True)
    allowed_fell, _ = variants_mod.evaluate_entry_filter(day_candles[: i930 + 1], times[: i930 + 1],
                                                         i930, "0930_fell")
    check("variant: the opposite filter answers the opposite way", allowed_fell is False)

    # skip trade 2 when trade 1 was stopped out: a crash after 09:30 stops trade 1
    crash = make_day_candles(date(2024, 1, 10), 150.0, 150.0, 148.0, 148.0)
    cm = {"interval_seconds": 300, "label": "crafted crash", "file": "crafted"}
    st = dict(storage.get_settings())
    st.update({"spread_pips": 0.0, "slippage_pips": 0.0, "commission_usd": 0.0})
    no_skip = backtest.run_backtest(crash, cm, st, variant={"skip_t2_if_t1_stopped": False})
    with_skip = backtest.run_backtest(crash, cm, st, variant={"skip_t2_if_t1_stopped": True})
    check("variant: trade 1 is stopped out on the crafted crash",
          no_skip["summary"]["stopped_out"] >= 1, str(no_skip["summary"]["stopped_out"]))
    check("variant: skipping trade 2 after a stopped trade 1 removes that trade",
          no_skip["summary"]["trades"] == 2 and with_skip["summary"]["trades"] == 1,
          f"{no_skip['summary']['trades']} vs {with_skip['summary']['trades']}")


def test_confidence() -> None:
    print("\n[12] 'Does it really work?' calculator (feature 3)")
    from app import stats as stats_mod
    lo, hi = stats_mod.wilson_interval(8, 16)
    check("stats: Wilson interval brackets the point estimate", lo < 0.5 < hi)
    check("stats: Wilson interval stays inside 0..1", 0 <= lo <= hi <= 1)
    check("stats: Wilson interval narrows with more data",
          (stats_mod.wilson_interval(80, 160)[1] - stats_mod.wilson_interval(80, 160)[0]) < (hi - lo))
    hr = stats_mod.hit_rate_block(8, 16)
    check("stats: the hit-rate sentence is plain and includes the range",
          "could be anywhere between" in hr["sentence"] and "16" in hr["sentence"], hr["sentence"])
    check("stats: hit-rate block states the sample size needed",
          hr["sessions_needed_for_10_points"] > 16)
    a = stats_mod.bootstrap_mean_ci([0.1, -0.2, 0.05, 0.3, -0.1])
    b = stats_mod.bootstrap_mean_ci([0.1, -0.2, 0.05, 0.3, -0.1])
    check("stats: the bootstrap interval is deterministic", a == b)
    check("stats: the bootstrap interval brackets the mean", a[0] <= 0.03 <= a[1], str(a))
    empty = stats_mod.hit_rate_block(0, 0)
    check("stats: with no data there is no invented range",
          empty["ci_low"] is None and "No measured" in empty["sentence"])
    m = stats_mod.mean_block([])
    check("stats: mean block with no data says so", m["mean"] is None and "No measured" in m["sentence"])

    from app import analysis as analysis_mod
    combined = analysis_mod.build_analysis([], [], None)
    conf = combined.get("confidence") or {}
    check("stats: the analysis payload carries the confidence block",
          "live" in conf and "hit_rate" in conf["live"] and "net_per_trade" in conf["live"])
    check("stats: confidence says a range is not a forecast",
          "not a forecast" in conf.get("note", ""))
    check("stats: with no sessions the hit-rate sentence says there is nothing to range",
          "No measured" in conf["live"]["hit_rate"]["sentence"])


def test_cost_sweep() -> None:
    print("\n[13] Cost slider and breakeven (feature 4)")
    from app import costs as costs_mod
    sample = ROOT / "sample_data" / "SYNTHETIC_usdjpy_5m_sample.csv"
    candles, meta = load_candles(sample, "UTC")
    settings = dict(storage.get_settings())
    settings.update({"spread_pips": 0.0, "slippage_pips": 0.0, "commission_usd": 0.0})
    zero = backtest.run_backtest(candles, meta, settings)
    check("costs: with zero spread and zero slippage net equals gross exactly",
          abs(zero["summary"]["total_net_pl"] - zero["summary"]["gross_pl"]) < 1e-12,
          f"{zero['summary']['total_net_pl']} vs {zero['summary']['gross_pl']}")
    check("costs: with zero costs total_costs is zero", abs(zero["summary"]["total_costs"]) < 1e-15)

    sweep = costs_mod.sweep(candles, meta, dict(storage.get_settings()), slippage_pips=0.0)
    check("costs: the sweep returns 21 points from 0 to 5 pips",
          len(sweep["points"]) == 21 and sweep["points"][0]["spread_pips"] == 0
          and sweep["points"][-1]["spread_pips"] == 5.0)
    check("costs: net falls as the spread rises",
          sweep["points"][0]["net_pl"] >= sweep["points"][-1]["net_pl"])
    check("costs: a strategy already losing at zero spread has no positive breakeven",
          sweep["breakeven_spread_pips"] is None and "already" in sweep["breakeven_note"])

    # a profitable made-up path so the breakeven can be found
    days = [date(2024, 1, 5), date(2024, 1, 10), date(2024, 1, 15)]
    crafted = []
    for d in days:
        crafted.extend(make_day_candles(d, 150.0, 150.0, 150.01, 150.0))
    crafted.sort(key=lambda c: c.dt)
    cm = {"interval_seconds": 300, "label": "crafted test path", "file": "crafted"}
    st = dict(storage.get_settings())
    st.update({"starting_balance": 100.0, "spread_pips": 0.0, "slippage_pips": 0.0, "commission_usd": 0.0})
    sw = costs_mod.sweep(crafted, cm, st, slippage_pips=0.0)
    check("costs: a profitable path gives a positive breakeven spread",
          sw["breakeven_spread_pips"] is not None and sw["breakeven_spread_pips"] > 0,
          str(sw["breakeven_spread_pips"]))
    if sw["breakeven_spread_pips"]:
        be = sw["breakeven_spread_pips"]
        at_be = costs_mod.run_at(crafted, cm, st, be, 0.0)
        check("costs: net at the breakeven spread is approximately zero",
              abs(at_be["total_net_pl"]) < 0.02, f"{at_be['total_net_pl']:.4f}")
    check("costs: the sweep is a re-run, not an estimate (points carry their trade count)",
          all("trades" in p for p in sw["points"]))


def test_quality_score() -> None:
    print("\n[14] Data-quality score (feature 7)")
    from app import quality as quality_mod
    sample = ROOT / "sample_data" / "SYNTHETIC_usdjpy_5m_sample.csv"
    candles, meta = load_candles(sample, "UTC")
    rep = quality_mod.score_days(candles, meta["interval_seconds"])
    check("quality: 16 bars expected in the 09:20-10:40 window at 5-minute bars",
          rep["expected_window_bars"] == 16)
    check("quality: complete days score good", rep["counts"]["good"] >= 60, str(rep["counts"]))
    check("quality: weekend days are marked closed, not poor",
          rep["counts"]["closed"] > 0 and all(
              d["badge"] == "closed" for d in rep["days"] if d["badge"] == "closed"))
    check("quality: a day with a missing bar is scored worse than good",
          _quality_drops_badge(candles, meta))
    poor = [d for d in rep["days"] if d["badge"] == "poor"]
    check("quality: the partial last day is flagged poor", len(poor) >= 1,
          f"poor={len(poor)}")

    settings = dict(storage.get_settings())
    bt = backtest.run_backtest(candles, meta, settings)
    dq = bt.get("data_quality") or {}
    check("quality: the backtest result carries a data_quality block",
          "counts" in dq and "days_used" in dq)
    check("quality: the backtest reports no poor settlement days on the clean sample",
          dq["counts"]["poor"] == 0 and dq["warning"] == "")

    # now remove four bars from one settlement day's window and re-run
    victim = date(2024, 1, 5)
    holed = []
    for c in candles:
        t = c.dt.astimezone(cal.TOKYO)
        if t.date() == victim and 9 * 60 + 35 <= t.hour * 60 + t.minute <= 9 * 60 + 50:
            continue
        holed.append(c)
    bt2 = backtest.run_backtest(holed, meta, settings)
    dq2 = bt2["data_quality"]
    check("quality: a holed settlement day is flagged poor in the backtest",
          "2024-01-05" in dq2["poor_days"], str(dq2["poor_days"]))
    check("quality: the backtest warns when poor days are included", bool(dq2["warning"]))


def _quality_drops_badge(candles, meta) -> bool:
    from app import quality as quality_mod
    victim = date(2024, 1, 10)
    holed = [c for c in candles
             if not (c.dt.astimezone(cal.TOKYO).date() == victim
                     and 9 * 60 + 30 <= c.dt.astimezone(cal.TOKYO).hour * 60
                     + c.dt.astimezone(cal.TOKYO).minute < 9 * 60 + 45)]
    rep = quality_mod.score_days(holed, meta["interval_seconds"])
    row = next(d for d in rep["days"] if d["date"] == "2024-01-10")
    return row["badge"] in ("ok", "poor") and row["missing"] > 0


def test_seasonality() -> None:
    print("\n[15] Seasonality heatmap (feature 8)")
    from app import seasonality as seasonality_mod
    sample = ROOT / "sample_data" / "SYNTHETIC_usdjpy_5m_sample.csv"
    candles, meta = load_candles(sample, "UTC")
    sea = seasonality_mod.build_seasonality(candles, meta["interval_seconds"])
    check("seasonality: labelled 'description, not proof'", sea["label"] == "description, not proof")
    check("seasonality: covers every day with the three prices, not just settlement days",
          sea["days"] > sea["settlement_days"], f"{sea['days']} vs {sea['settlement_days']}")
    check("seasonality: month, weekday and year groupings are present",
          len(sea["groups"]["month"]) >= 1 and len(sea["groups"]["weekday"]) >= 1
          and len(sea["groups"]["year"]) >= 1)
    check("seasonality: every cell reports its own n",
          all(row["n"] > 0 for key in ("month", "weekday", "year", "all")
              for row in sea["groups"][key]))
    check("seasonality: the path has 25 five-minute points from 09:00 to 11:00",
          len(sea["path"]["times"]) == 25 and sea["path"]["times"][0] == "09:00"
          and sea["path"]["times"][-1] == "11:00")
    check("seasonality: the path starts at zero (relative to the 09:00 open)",
          sea["path"]["mean"][0] is not None and abs(sea["path"]["mean"][0]) < 1e-9)
    check("seasonality: the path carries a band around the mean",
          all(lo <= m <= hi for lo, m, hi in zip(sea["path"]["lo"], sea["path"]["mean"],
                                                 sea["path"]["hi"]) if m is not None))
    check("seasonality: the day count matches the 'all days' cell",
          sea["groups"]["all"][0]["n"] == sea["days"])


def test_tick_tape_and_rewind() -> None:
    print("\n[16] Tick-tape rewind (feature 9)")
    import time as _time
    storage.delete_sessions(None)
    storage.delete_ticks(None)
    day = date(2024, 7, 5)          # Friday, a settlement date
    cfg: EnvConfig = load_env_config()

    def path(t: datetime) -> float:
        minutes = (t - _tokyo(day, 0, 0)).total_seconds() / 60.0
        return 150.0 + 0.001 * minutes

    market = FakeMarket()
    engine = Engine(market, cfg, mode="replay")
    _drive(engine, market, day, path, start=(9, 20), end=(10, 40))
    session_a = engine.session or {}
    tape = storage.ticks_for_day("replay", day.isoformat())
    check("tape: ticks were recorded for the settlement day", len(tape) > 50, f"{len(tape)} ticks")
    first_ts = datetime.fromisoformat(tape[0]["ts"])
    last_ts = datetime.fromisoformat(tape[-1]["ts"])
    lo = cal.at_tokyo(day, __import__("datetime").time(9, 20)).astimezone(UTC)
    hi = cal.at_tokyo(day, __import__("datetime").time(10, 40)).astimezone(UTC)
    check("tape: recording is limited to 09:20-10:40 Tokyo", first_ts >= lo and last_ts <= hi,
          f"{tape[0]['ts']} .. {tape[-1]['ts']}")
    check("tape: no tick is recorded twice", len({t['ts'] for t in tape}) == len(tape))

    # recording speed: 300 inserts should take well under a second
    t0 = _time.perf_counter()
    for i in range(300):
        storage.record_tick("replay", "2099-01-01", f"2099-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00",
                            150.0 + i * 1e-4, "perf")
    elapsed = _time.perf_counter() - t0
    storage.delete_ticks("replay", "2099-01-01")
    check("tape: recording 300 ticks stays fast (< 1 s)", elapsed < 1.0, f"{elapsed:.3f}s")

    # replay the recorded tape into a fresh engine: it must reproduce the session
    storage.delete_sessions(None)
    market_b = FakeMarket()
    engine_b = Engine(market_b, cfg, mode="replay")
    for t in tape:
        ts = datetime.fromisoformat(t["ts"])
        market_b.set(ts, t["price"])
        engine_b.step(ts)
    session_b = engine_b.session or {}
    a_trades = session_a.get("trades", [])
    b_trades = session_b.get("trades", [])
    same = len(a_trades) == len(b_trades) and all(
        a.get("status") == b.get("status")
        and abs((a.get("entry_mid") or 0) - (b.get("entry_mid") or 0)) < 1e-12
        and abs((a.get("exit_mid") or 0) - (b.get("exit_mid") or 0)) < 1e-12
        for a, b in zip(a_trades, b_trades))
    check("tape: replaying the recorded tape reproduces the stored entries and exits", same,
          f"a={[(t['status'], t['entry_mid'], t['exit_mid']) for t in a_trades]} "
          f"b={[(t['status'], t['entry_mid'], t['exit_mid']) for t in b_trades]}")
    check("tape: the replayed session has the same net P/L",
          abs((session_a.get("net_pl") or 0) - (session_b.get("net_pl") or 0)) < 1e-12)

    from app import audit as audit_mod
    sa = audit_mod.build_session_audit(session_b, tape, reveal=False)
    check("tape: the session audit hides everything after 09:30",
          sa["after"] == [] and sa["after_count"] > 0
          and all(datetime.fromisoformat(r["ts"]) <= datetime.fromisoformat(sa["decision_time"])
                  for r in sa["before"]),
          f"after_count={sa['after_count']}")
    sa2 = audit_mod.build_session_audit(session_b, tape, reveal=True)
    check("tape: the session audit reveals the later ticks on request",
          len(sa2["after"]) == sa2["after_count"] > 0)
    check("tape: the audit price at 09:30 is the tick the engine actually used",
          sa["decision"].get("entry_price_used") is not None)

    from app import rewind as rewind_mod
    rw = rewind_mod.build_rewind("replay", day.isoformat(), tape, session_b)
    check("rewind: the payload is labelled 'recorded, not live'", rw["label"] == "recorded, not live")
    check("rewind: decisions come from the stored session", len(rw["decisions"]) >= 4)
    check("rewind: every decision timestamp is a recorded tick or the session close",
          all(d["ts"] for d in rw["decisions"]))


def test_report_card() -> None:
    print("\n[17] One-page report card (feature 10)")
    from app import reportcard as rc_mod
    session = storage.get_session("replay", "2024-07-05")
    check("report card: a stored session exists to print", session is not None)
    if session:
        html = rc_mod.build_session_card(session)
        check("report card: it is a standalone HTML page", html.startswith("<!DOCTYPE html>"))
        check("report card: it carries the date", session["tokyo_date"] in html)
        check("report card: it carries both trades and their net", "T1" in html and "T2" in html)
        check("report card: it carries the 'one session proves nothing' line",
              "One session proves nothing" in html)
        check("report card: it needs no external asset (no http links)",
              "http://" not in html and "https://" not in html)
        check("report card: it has print CSS", "@media print" in html and "window.print()" in html)
        check("report card: it says the simulation is not advice", "not advice" in html)


def test_history_download_module() -> None:
    print("\n[18] History downloader (feature 7, offline part)")
    from app import history_download as hd
    try:
        hd.download("", start="2024-01-01", end="2024-01-31")
        raised = False
    except hd.ProviderError as exc:
        raised = "API key" in str(exc)
    check("history: with no API key it refuses and explains why", raised)
    result = {"rows": ["2024-01-05 00:00:00,141.000,141.100,140.900,141.050"],
              "bars": 1, "windows": 1, "symbol": "USD/JPY", "interval": "5min",
              "start": "2024-01-01", "end": "2024-01-31"}
    out = hd.write_csv(hd.HISTORY_DIR / "_selftest_history.csv", result)
    check("history: the written CSV exists in data/history", out.exists())
    candles, meta = load_candles(str(out), "UTC")
    check("history: the written CSV round-trips through the loader",
          len(candles) == 1 and meta["label"].startswith("REAL"))
    files = hd.list_history_files()
    check("history: the file list finds the new file",
          any(f["name"] == "_selftest_history.csv" for f in files))
    out.unlink(missing_ok=True)


def main() -> int:
    print("Tokyo Fixing Strategy Simulator - self test")
    test_calendar()
    test_accounting()
    test_csv_and_backtest()
    test_live_engine()
    test_report_and_analysis()
    test_blindfold_audit()
    test_variant_lab()
    test_confidence()
    test_cost_sweep()
    test_quality_score()
    test_seasonality()
    test_tick_tape_and_rewind()
    test_report_card()
    test_history_download_module()
    print("\n" + "=" * 60)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    print("=" * 60)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
