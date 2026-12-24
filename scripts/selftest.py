"""Comprehensive self-test suite for Tokyo Fixing Sim v2.

Run: python3 scripts/selftest.py
Zero external test-runner dependencies required.
"""

from __future__ import annotations

import sys
import tempfile
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.accounting import (
    calculate_trade_pl,
    compute_notional_usd,
    compute_stop_price,
)
from app.analysis import analyze_sessions, bootstrap_mean_ci_95, wilson_ci_95
from app.audit import build_blindfold_audit
from app.backtest import run_backtest
from app.calendar_utils import (
    jst_dt,
    load_holidays,
    settlement_dates_for_month,
    settlement_dates_in_range,
)
from app.config import DEFAULT_SETTINGS, JST, UTC, validate_settings
from app.csvdata import parse_csv_text
from app.engine import (
    STATE_SESSION_COMPLETED,
    STATE_SESSION_SKIPPED,
    STATE_T1_ACTIVE,
    STATE_T1_CLOSED,
    STATE_T2_ACTIVE,
    STATE_WAITING_ENTRY,
    TradingEngine,
)
from app.market import Quote
from app.report import build_session_report, render_report_card_html
from app.rewind import replay_tick_tape
from app.seasonality import compute_seasonality
from app.storage import Storage
from app.variants import run_variant_comparison

_PASSED = 0
_FAILED = 0


def check(name: str, fn) -> None:
    global _PASSED, _FAILED
    try:
        fn()
        _PASSED += 1
        print(f"  PASS  {name}")
    except Exception as exc:
        _FAILED += 1
        print(f"  FAIL  {name}: {exc}")


def _make_csv_from_bars(bars: list[tuple[date, int, int, float, float, float, float]]) -> str:
    """bars: list of (tokyo_date, hour_jst, min_jst, open, high, low, close)."""
    lines = ["# label: Test Dataset", "datetime,open,high,low,close"]
    for d, hh, mm, o, h, lo, c in bars:
        dt_utc = datetime.combine(d, time(hh, mm), tzinfo=JST).astimezone(UTC)
        lines.append(f"{dt_utc.strftime('%Y-%m-%d %H:%M:%S')},{o:.4f},{h:.4f},{lo:.4f},{c:.4f}")
    return "\n".join(lines) + "\n"


def _standard_day_bars(
    d: date,
    p0900: float = 155.00,
    p0930: float = 155.00,
    p0955: float = 155.20,
    p1030: float = 155.05,
    extra_overrides: dict[tuple[int, int], tuple[float, float, float, float]] | None = None,
) -> list[tuple[date, int, int, float, float, float, float]]:
    overrides = extra_overrides or {}
    slots = [
        (9, 0), (9, 5), (9, 10), (9, 15), (9, 20), (9, 25),
        (9, 30), (9, 35), (9, 40), (9, 45), (9, 50),
        (9, 55), (10, 0), (10, 5), (10, 10), (10, 15), (10, 20), (10, 25),
        (10, 30), (10, 35), (10, 40), (10, 50), (11, 0),
    ]
    out = []
    for hm in slots:
        if hm in overrides:
            o, h, lo, c = overrides[hm]
        elif hm < (9, 30):
            o = p0900
            h, lo, c = o + 0.01, o - 0.01, o
        elif hm < (9, 55):
            o = p0930
            h, lo, c = o + 0.01, o - 0.01, o
        elif hm < (10, 30):
            o = p0955
            h, lo, c = o + 0.01, o - 0.01, o
        else:
            o = p1030
            h, lo, c = o + 0.01, o - 0.01, o
        out.append((d, hm[0], hm[1], o, h, lo, c))
    return out


# ── 1. Calendar ──────────────────────────────────────────────────────────────

def test_calendar_weekend_rollback():
    # In 2025-04: April 5 is Saturday -> Friday 2025-04-04; April 20 is Sunday -> Friday 2025-04-18
    m = settlement_dates_for_month(2025, 4)
    assert date(2025, 4, 4) in m, "Saturday 2025-04-05 should roll back to Friday 2025-04-04"
    assert date(2025, 4, 5) not in m
    assert m[date(2025, 4, 4)].rolled_from_weekend is True
    assert date(2025, 4, 18) in m, "Sunday 2025-04-20 should roll back to Friday 2025-04-18"
    assert date(2025, 4, 20) not in m
    assert m[date(2025, 4, 18)].nominal_dates == ("2025-04-20",)


def test_calendar_feb_30_skipped():
    m = settlement_dates_for_month(2025, 2)
    assert len(m) == 5, f"February should have 5 settlement dates (no Feb 30), got {len(m)}"
    for info in m.values():
        assert not info.iso_date.endswith("-30")
        assert all(not n.endswith("-30") for n in info.nominal_dates)


def test_calendar_dedupe_same_friday():
    # Force two nominal days (Saturday 5 and Sunday 6) that both roll to Friday 4
    m = settlement_dates_for_month(2025, 4, nominal_days=(5, 6))
    assert list(m.keys()) == [date(2025, 4, 4)], f"Expected deduplicated single Friday, got {list(m.keys())}"
    assert m[date(2025, 4, 4)].nominal_dates == ("2025-04-05", "2025-04-06")


def test_calendar_holidays_loaded_and_marked():
    with tempfile.TemporaryDirectory() as tmp:
        hp = Path(tmp) / "holidays.txt"
        hp.write_text("# comment\n2025-01-10  # Bank holiday\n", encoding="utf-8")
        hols = load_holidays(hp)
        assert date(2025, 1, 10) in hols
        assert "Bank holiday" in hols[date(2025, 1, 10)]
        infos = settlement_dates_in_range(date(2025, 1, 1), date(2025, 1, 15), holidays=hols)
        d10 = next(i for i in infos if i.tokyo_date == date(2025, 1, 10))
        assert d10.is_holiday is True


# ── 2. Cost identity & settings ──────────────────────────────────────────────

def test_cost_identity_exact():
    for side in ("LONG", "SHORT"):
        for spread, slip, comm in [(0.0, 0.0, 0.0), (1.0, 0.2, 0.0), (1.5, 0.4, 0.25), (3.2, 0.8, 1.0)]:
            pl = calculate_trade_pl(
                side=side,
                notional_usd=100.0,
                entry_mid=155.250,
                exit_mid=155.610,
                spread_pips=spread,
                slippage_pips=slip,
                commission_usd=comm,
            )
            diff = abs((pl.gross_pl - pl.spread_cost - pl.slippage_cost - pl.commission) - pl.net_pl)
            assert diff < 1e-12, f"Identity failed for {side}: diff={diff}"
            # Cent-rounded display reconciliation
            gc = Decimal(pl.gross_cents)
            sc = Decimal(pl.spread_cents)
            slc = Decimal(pl.slippage_cents)
            cc = Decimal(pl.commission_cents)
            nc = Decimal(pl.net_cents)
            assert gc - sc - slc - cc == nc, f"Display cents mismatch: {gc} - {sc} - {slc} - {cc} != {nc}"
            if spread == 0 and slip == 0 and comm == 0:
                assert pl.net_pl == pl.gross_pl


def test_no_leverage_and_settings_validation():
    assert compute_notional_usd(100.0, 1.0) == 100.0
    assert compute_notional_usd(100.0, 1.5) == 100.0
    try:
        validate_settings({"notional_fraction": 2.0})
        raise AssertionError("Should reject notional_fraction > 1.0")
    except ValueError:
        pass
    try:
        validate_settings({"spread_pips": -1.0})
        raise AssertionError("Should reject negative spread")
    except ValueError:
        pass
    try:
        validate_settings({"stop_loss_pct": 0.0})
        raise AssertionError("Should reject 0% stop loss")
    except ValueError:
        pass


# ── 3. Backtest invariants ───────────────────────────────────────────────────

def test_backtest_no_lookahead_exit_candle_open_only():
    d = date(2025, 1, 10)  # Friday settlement date
    # At 09:55 (T1 exit candle), put a violent LOW that would hit stop if checked —
    # exit candle must contribute ONLY its open (155.30), never its low (150.00)!
    # At 10:30 (T2 exit candle), put a violent HIGH (165.00) — must use open (155.10) only!
    bars = _standard_day_bars(
        d,
        p0930=155.00,
        p0955=155.30,
        p1030=155.10,
        extra_overrides={
            (9, 55): (155.30, 155.35, 150.00, 150.10),
            (10, 30): (155.10, 165.00, 155.05, 164.00),
        },
    )
    ds = parse_csv_text(_make_csv_from_bars(bars), input_tz_name="UTC")
    settings = dict(DEFAULT_SETTINGS)
    settings["spread_pips"] = 0.0
    settings["slippage_pips"] = 0.0
    bt = run_backtest(ds, settings)
    sess = bt["sessions"][0]
    assert sess["state"] == STATE_SESSION_COMPLETED
    t1, t2 = sess["trades"]
    assert t1["exit_reason"] == "TIME_EXIT", f"Expected TIME_EXIT, got {t1['exit_reason']}"
    assert abs(t1["exit_mid"] - 155.30) < 1e-6
    assert t2["exit_reason"] == "TIME_EXIT", f"Expected TIME_EXIT, got {t2['exit_reason']}"
    assert abs(t2["exit_mid"] - 155.10) < 1e-6
    # Zero cost => net == gross exactly
    assert bt["summary"]["total_net_pl"] == bt["summary"]["total_gross_pl"]
    assert abs(bt["summary"]["ending_balance"] - (100.0 + bt["summary"]["total_net_pl"])) < 1e-12


def test_backtest_stop_intrabar_and_gap():
    d1 = date(2025, 1, 10)  # Intrabar stop on T1 at 09:40; gap stop on T2 at 10:05
    stop1 = compute_stop_price("LONG", 155.00, 0.5)
    stop2 = compute_stop_price("SHORT", 155.00, 0.5)
    bars = _standard_day_bars(
        d1,
        p0930=155.00,
        p0955=155.00,
        p1030=155.00,
        extra_overrides={
            (9, 40): (154.90, 154.95, 153.50, 154.00),  # crosses stop1 intrabar
            (10, 5): (156.50, 156.60, 156.40, 156.55),  # opens beyond stop2 (gap)
        },
    )
    ds = parse_csv_text(_make_csv_from_bars(bars), input_tz_name="UTC")
    s = dict(DEFAULT_SETTINGS)
    s["spread_pips"] = 0.0
    s["slippage_pips"] = 0.0
    bt = run_backtest(ds, s)
    t1, t2 = bt["sessions"][0]["trades"]
    assert t1["exit_reason"] == "STOP_LOSS"
    assert abs(t1["exit_mid"] - stop1) < 1e-6
    assert t2["exit_reason"] == "STOP_GAP"
    assert abs(t2["exit_mid"] - 156.50) < 1e-6


def test_backtest_skipped_date_not_scored_zero():
    # Include Jan 10 (no candles) and Jan 15 (valid candles)
    d15 = date(2025, 1, 15)
    d05 = date(2025, 1, 6)  # non-settlement day just to stretch dataset range past Jan 10
    bars = _standard_day_bars(d05) + _standard_day_bars(d15, p0930=155.00, p0955=155.20, p1030=155.00)
    ds = parse_csv_text(_make_csv_from_bars(bars), input_tz_name="UTC")
    bt = run_backtest(ds, dict(DEFAULT_SETTINGS))
    skipped = [s for s in bt["sessions"] if s["state"] == STATE_SESSION_SKIPPED]
    assert any(s["tokyo_date"] == "2025-01-10" for s in skipped)
    assert bt["summary"]["completed_sessions"] == 1
    assert bt["summary"]["closed_trades"] == 2
    assert bt["summary"]["skipped_sessions"] >= 1


def test_backtest_zero_cost_equals_gross():
    sample_path = ROOT_DIR / "sample_data" / "SYNTHETIC_usdjpy_5m_sample.csv"
    if not sample_path.exists():
        from scripts.make_synthetic_sample import generate_synthetic_csv
        generate_synthetic_csv()
    from app.csvdata import load_csv_file
    ds = load_csv_file(sample_path)
    s = dict(DEFAULT_SETTINGS)
    s["spread_pips"] = 0.0
    s["slippage_pips"] = 0.0
    s["commission"] = 0.0
    bt = run_backtest(ds, s)
    assert bt["summary"]["total_costs"] == 0.0
    assert abs(bt["summary"]["total_net_pl"] - bt["summary"]["total_gross_pl"]) < 1e-12


# ── 4. Live state machine ────────────────────────────────────────────────────

def _make_engine(tmp_dir: str, mode: str = "live") -> tuple[TradingEngine, Storage]:
    st = Storage(Path(tmp_dir) / "test.sqlite3")
    eng = TradingEngine(storage=st, mode=mode, stale_threshold_s=180, entry_grace_s=120, record_ticks=True)
    return eng, st


def test_live_engine_happy_path_and_restart_resume():
    d = date(2025, 1, 10)  # Friday settlement date
    with tempfile.TemporaryDirectory() as tmp:
        eng, st = _make_engine(tmp)
        try:
            q0 = Quote(155.00, jst_dt(d, (9, 25)), "twelvedata", "Test")
            assert eng.step(jst_dt(d, (9, 25)), q0)["state"] == STATE_WAITING_ENTRY

            q1 = Quote(155.00, jst_dt(d, (9, 30)), "twelvedata", "Test")
            assert eng.step(jst_dt(d, (9, 30)), q1)["state"] == STATE_T1_ACTIVE

            # Simulate restart mid-session with a fresh engine instance on the same DB
            eng2 = TradingEngine(storage=st, mode="live", stale_threshold_s=180, entry_grace_s=120, record_ticks=True)
            q2 = Quote(155.30, jst_dt(d, (9, 55)), "twelvedata", "Test")
            r2 = eng2.step(jst_dt(d, (9, 55)), q2)
            assert r2["state"] == STATE_T2_ACTIVE, f"Expected T2_ACTIVE after restart resume, got {r2['state']}"

            q3 = Quote(155.10, jst_dt(d, (10, 30)), "twelvedata", "Test")
            r3 = eng2.step(jst_dt(d, (10, 30)), q3)
            assert r3["state"] == STATE_SESSION_COMPLETED
            sess = r3["session"]
            assert abs(sess["balance_after"] - (100.0 + sess["net_pl"])) < 1e-9
            assert abs((sess["gross_pl"] - sess["costs"]) - sess["net_pl"]) < 1e-9
        finally:
            st.close()


def test_live_engine_missed_entry_and_no_price():
    d = date(2025, 1, 10)
    with tempfile.TemporaryDirectory() as tmp:
        eng, st = _make_engine(tmp)
        try:
            # First step arrives 125 s after 09:30 -> T1 MUST be missed (never back-filled)
            late_t1 = jst_dt(d, (9, 30)) + timedelta(seconds=125)
            r1 = eng.step(late_t1, Quote(155.00, late_t1, "twelvedata", "Test"))
            assert r1["state"] == STATE_T1_CLOSED
            assert r1["session"]["trades"][0]["status"] == "MISSED"

            # No quote at 09:55 past grace -> T2 missed -> SESSION_SKIPPED
            late_t2 = jst_dt(d, (9, 55)) + timedelta(seconds=130)
            r2 = eng.step(late_t2, None)
            assert r2["state"] == STATE_SESSION_SKIPPED
            assert r2["session"]["trades"][1]["status"] == "MISSED"
        finally:
            st.close()


def test_live_engine_stale_quote_ignored():
    d = date(2025, 1, 10)
    with tempfile.TemporaryDirectory() as tmp:
        eng, st = _make_engine(tmp)
        try:
            # Quote is 200 s old (> 180 s stale threshold)
            now = jst_dt(d, (9, 30))
            stale_q = Quote(155.00, now - timedelta(seconds=200), "twelvedata", "Test")
            r1 = eng.step(now, stale_q)
            assert r1["session"]["trades"][0]["status"] == "PENDING", "Stale quote must not open a trade"

            # Open with fresh quote at +30s (within 120s grace)
            t_late = now + timedelta(seconds=30)
            fresh_q = Quote(155.00, t_late, "twelvedata", "Test")
            r2 = eng.step(t_late, fresh_q)
            assert r2["state"] == STATE_T1_ACTIVE
            assert "30 s" in (r2["session"]["trades"][0]["late_note"] or "")

            # Try to stop out using a stale quote -> must be ignored
            t_check = jst_dt(d, (9, 40))
            stale_crash = Quote(140.00, t_check - timedelta(seconds=250), "twelvedata", "Test")
            r3 = eng.step(t_check, stale_crash)
            assert r3["state"] == STATE_T1_ACTIVE, "Stale quote must not close a trade"

            # Fresh quote beyond stop closes at first observed price beyond stop
            crash_q = Quote(154.00, t_check, "twelvedata", "Test")
            r4 = eng.step(t_check, crash_q)
            t1 = r4["session"]["trades"][0]
            assert t1["exit_reason"] == "STOP_LOSS"
            assert t1["exit_mid"] == 154.00
            assert "first observed price beyond stop" in (t1["stop_fill_note"] or "")
        finally:
            st.close()


def test_live_engine_date_rollover_interrupted():
    d1 = date(2025, 1, 10)
    d2 = date(2025, 1, 11)
    with tempfile.TemporaryDirectory() as tmp:
        eng, st = _make_engine(tmp)
        try:
            eng.step(jst_dt(d1, (9, 30)), Quote(155.00, jst_dt(d1, (9, 30)), "twelvedata", "Test"))
            # Jump to next Tokyo date while T1 is still open
            eng.step(jst_dt(d2, (8, 0)), Quote(156.00, jst_dt(d2, (8, 0)), "twelvedata", "Test"))
            old = st.get_session("live", "2025-01-10")
            assert old is not None and old["interrupted"] is True
            assert old["trades"][0]["status"] == "INTERRUPTED"
            assert old["net_pl"] == 0.0
        finally:
            st.close()


def test_separate_books():
    with tempfile.TemporaryDirectory() as tmp:
        eng_live, st = _make_engine(tmp, mode="live")
        eng_rep = TradingEngine(storage=st, mode="replay", record_ticks=False)
        try:
            d = date(2025, 1, 10)
            eng_live.step(jst_dt(d, (9, 30)), Quote(155.00, jst_dt(d, (9, 30)), "twelvedata", "L"))
            eng_rep.step(jst_dt(d, (9, 30)), Quote(156.00, jst_dt(d, (9, 30)), "replay", "R", is_synthetic=True))
            sl = st.get_session("live", "2025-01-10")
            sr = st.get_session("replay", "2025-01-10")
            assert sl["trades"][0]["entry_mid"] == 155.00
            assert sr["trades"][0]["entry_mid"] == 156.00
        finally:
            st.close()


# ── 5. Analysis & six questions ──────────────────────────────────────────────

def test_six_questions_and_confidence_ranges():
    # Craft 4 sessions: (both), (h1 only), (h2 only), (neither)
    def mk_sess(ds_str: str, t1_in: float, t1_out: float, t2_in: float, t2_out: float) -> dict:
        p1 = calculate_trade_pl("LONG", 100.0, t1_in, t1_out, 1.0, 0.2, 0.0)
        p2 = calculate_trade_pl("SHORT", 100.0, t2_in, t2_out, 1.0, 0.2, 0.0)
        return {
            "tokyo_date": ds_str,
            "state": STATE_SESSION_COMPLETED,
            "gross_pl": p1.gross_pl + p2.gross_pl,
            "costs": p1.total_costs + p2.total_costs,
            "net_pl": p1.net_pl + p2.net_pl,
            "trades": [
                {"id": 1, "status": "CLOSED", **p1.to_dict()},
                {"id": 2, "status": "CLOSED", **p2.to_dict()},
            ],
        }

    sessions = [
        mk_sess("2025-01-10", 155.00, 155.20, 155.20, 155.05),  # both
        mk_sess("2025-01-15", 155.00, 155.15, 155.15, 155.30),  # h1 only
        mk_sess("2025-01-20", 155.00, 154.90, 154.90, 154.75),  # h2 only
        mk_sess("2025-01-25", 155.00, 154.85, 154.85, 155.00),  # neither
    ]
    res = analyze_sessions(sessions, starting_balance=100.0)
    qs = {q["id"]: q for q in res["six_questions"]}
    assert qs["q1_rise_0930_0955"]["hits"] == 2
    assert qs["q2_fall_0955_1030"]["hits"] == 2
    assert qs["q3_both"]["hits"] == 1
    assert qs["q4_only_one"]["hits"] == 2
    assert qs["q5_neither"]["hits"] == 1

    # Confidence intervals must always contain their point estimate
    for k, n in [(0, 5), (5, 5), (2, 4), (7, 16)]:
        ci = wilson_ci_95(k, n)
        assert ci["low_pct"] <= ci["point_pct"] <= ci["high_pct"]

    bci = bootstrap_mean_ci_95([0.12, -0.08, 0.05, -0.22, 0.19, 0.01])
    assert bci["low"] <= bci["point"] <= bci["high"]


# ── 6. Audit / Variants / Rewind / Seasonality / Report Card / Backup ────────

def test_blindfold_audit_no_future_data():
    d = date(2025, 1, 10)
    bars = _standard_day_bars(d, p0900=155.00, p0930=155.05, p0955=155.40, p1030=154.90)
    ds = parse_csv_text(_make_csv_from_bars(bars), input_tz_name="UTC")
    audit = build_blindfold_audit(ds, "2025-01-10", dict(DEFAULT_SETTINGS), reveal=False)
    assert audit["revealed"] is False
    assert "future_candles" not in audit
    assert "session_outcome" not in audit
    for c in audit["candles_before_decision"]:
        assert c["hm_jst"] < "09:30:00", f"Leaked candle at/after 09:30: {c['hm_jst']}"
    dq = audit["decision_quote"]
    assert "high" not in dq and "low" not in dq and "close" not in dq
    assert dq["entry_mid_open"] == 155.05

    revealed = build_blindfold_audit(ds, "2025-01-10", dict(DEFAULT_SETTINGS), reveal=True)
    assert revealed["revealed"] is True
    assert len(revealed["future_candles"]) > 0
    assert revealed["session_outcome"] is not None


def test_variant_condition_no_future_leak():
    d = date(2025, 1, 10)
    # 09:00 open = 155.10, 09:30 open = 155.00 (did NOT rise -> T1 should be skipped)
    bars_a = _standard_day_bars(d, p0900=155.10, p0930=155.00, p0955=155.80, p1030=156.00)
    # Mutate 09:30 high/low/close & everything after 09:30 wildly — T1 decision must NOT change!
    bars_b = _standard_day_bars(
        d,
        p0900=155.10,
        p0930=155.00,
        p0955=160.00,
        p1030=149.00,
        extra_overrides={(9, 30): (155.00, 170.00, 140.00, 169.00)},
    )
    ds_a = parse_csv_text(_make_csv_from_bars(bars_a), input_tz_name="UTC")
    ds_b = parse_csv_text(_make_csv_from_bars(bars_b), input_tz_name="UTC")
    opts = {"filter_prior_up": True}
    va = run_variant_comparison(ds_a, dict(DEFAULT_SETTINGS), opts)
    vb = run_variant_comparison(ds_b, dict(DEFAULT_SETTINGS), opts)
    # With T1 skipped and only T2 running, verify closed_trades == 1 in both
    assert va["variant"]["summary"]["closed_trades"] == 1
    assert vb["variant"]["summary"]["closed_trades"] == 1


def test_rewind_reproduces_stored_session():
    d = date(2025, 1, 10)
    with tempfile.TemporaryDirectory() as tmp:
        eng, st = _make_engine(tmp, mode="replay")
        try:
            tape = [
                ((9, 25), 155.00),
                ((9, 30), 155.02),
                ((9, 40), 155.18),
                ((9, 55), 155.25),
                ((10, 10), 155.12),
                ((10, 30), 155.04),
            ]
            for hm, px in tape:
                ts = jst_dt(d, hm)
                eng.step(ts, Quote(px, ts, "replay", "Test", is_synthetic=True))
            stored = st.get_session("replay", "2025-01-10")
            ticks = st.get_ticks("2025-01-10")
            assert len(ticks) == len(tape)
            rew = replay_tick_tape(
                ticks=ticks,
                settings=st.get_settings(),
                balance_before=stored["balance_before"],
                mode="replay",
            )
            assert rew["final_state"] == stored["state"]
            assert abs(rew["session"]["net_pl"] - stored["net_pl"]) < 1e-12
            assert abs(rew["session"]["balance_after"] - stored["balance_after"]) < 1e-12
        finally:
            st.close()


def test_report_card_renders_and_caveats():
    sess = {
        "mode": "backtest",
        "tokyo_date": "2025-01-10",
        "state": STATE_SESSION_COMPLETED,
        "balance_before": 100.0,
        "balance_after": 100.18,
        "gross_pl": 0.20,
        "costs": 0.02,
        "net_pl": 0.18,
        "is_synthetic": True,
        "trades": [
            {
                "id": 1, "label": "Trade 1", "side": "LONG", "status": "CLOSED",
                "entry_mid": 155.00, "exit_mid": 155.20, "entry_fill": 155.007,
                "exit_fill": 155.193, "stop_price": 154.232, "pips_mid": 20.0,
                "gross_pl": 0.13, "spread_cost": 0.01, "slippage_cost": 0.0,
                "commission": 0.0, "total_costs": 0.01, "net_pl": 0.12, "return_pct": 0.12,
                "display_cents": {"gross": "0.13", "spread": "0.01", "slippage": "0.00", "commission": "0.00", "net": "0.12"},
            },
            {
                "id": 2, "label": "Trade 2", "side": "SHORT", "status": "CLOSED",
                "entry_mid": 155.20, "exit_mid": 155.10, "entry_fill": 155.193,
                "exit_fill": 155.107, "stop_price": 155.969, "pips_mid": 10.0,
                "gross_pl": 0.07, "spread_cost": 0.01, "slippage_cost": 0.0,
                "commission": 0.0, "total_costs": 0.01, "net_pl": 0.06, "return_pct": 0.06,
                "display_cents": {"gross": "0.07", "spread": "0.01", "slippage": "0.00", "commission": "0.00", "net": "0.06"},
            },
        ],
    }
    sess["report"] = build_session_report(sess)
    assert "one session is not evidence" in sess["report"]["summary"].lower()
    html_out = render_report_card_html(sess, dict(DEFAULT_SETTINGS), note_text="Observed calm session.")
    assert "<!doctype html>" in html_out.lower()
    assert "USD/JPY 155.000" in html_out
    assert "One session is not evidence" in html_out
    assert "USD" in html_out and "₹" in html_out
    assert "Observed calm session." in html_out


def test_seasonality_all_days_and_backup_roundtrip():
    # Include both a non-settlement day (Jan 8) and a settlement day (Jan 10)
    bars = _standard_day_bars(date(2025, 1, 8), p0930=155.00, p0955=155.10, p1030=155.05) + \
           _standard_day_bars(date(2025, 1, 10), p0930=155.00, p0955=155.20, p1030=155.10)
    ds = parse_csv_text(_make_csv_from_bars(bars), input_tz_name="UTC")
    seas = compute_seasonality(ds)
    assert seas["days_with_fixing_window"] == 2
    assert seas["settlement_days_used"] == 1
    assert len(seas["intraday_path"]) == 25  # 09:00..11:00 in 5m steps

    with tempfile.TemporaryDirectory() as tmp:
        s1 = Storage(Path(tmp) / "a.sqlite3")
        s2 = Storage(Path(tmp) / "b.sqlite3")
        try:
            s1.update_settings({"spread_pips": 1.8, "usd_inr_rate": 86.0})
            s1.set_note("2025-01-10", "Journal test")
            s1.record_tick("2025-01-10", "2025-01-10T00:30:00+00:00", 155.123, "replay")
            blob = s1.export_backup()
            res = s2.restore_backup(blob)
            assert res["notes_restored"] == 1
            assert res["ticks_restored"] == 1
            assert s2.get_settings()["spread_pips"] == 1.8
            assert s2.get_note("2025-01-10")["text"] == "Journal test"
        finally:
            s1.close()
            s2.close()


def main() -> None:
    print("Running Tokyo Fixing Sim selftest suite...\n")
    tests = [
        ("Calendar: weekend roll-back (Sat/Sun → Fri)", test_calendar_weekend_rollback),
        ("Calendar: 30 February skipped", test_calendar_feb_30_skipped),
        ("Calendar: duplicate Friday dates merged once", test_calendar_dedupe_same_friday),
        ("Calendar: holidays.txt loading and skip reason", test_calendar_holidays_loaded_and_marked),
        ("Accounting: exact cost identity & cent reconciliation", test_cost_identity_exact),
        ("Accounting: no leverage & settings range validation", test_no_leverage_and_settings_validation),
        ("Backtest: no look-ahead (exit candle open only)", test_backtest_no_lookahead_exit_candle_open_only),
        ("Backtest: intrabar & gap stop loss handling", test_backtest_stop_intrabar_and_gap),
        ("Backtest: missing-data date is SESSION_SKIPPED", test_backtest_skipped_date_not_scored_zero),
        ("Backtest: zero cost => net == gross exactly", test_backtest_zero_cost_equals_gross),
        ("Engine: happy path & restart resume mid-session", test_live_engine_happy_path_and_restart_resume),
        ("Engine: missed entry (>120 s) & no price skipped", test_live_engine_missed_entry_and_no_price),
        ("Engine: stale quote ignored & live stop note", test_live_engine_stale_quote_ignored),
        ("Engine: Tokyo date rollover closes interrupted", test_live_engine_date_rollover_interrupted),
        ("Engine: live and replay books stay separate", test_separate_books),
        ("Analysis: six questions & Wilson/bootstrap CIs", test_six_questions_and_confidence_ranges),
        ("Lab/Audit: blindfold hides post-09:30 data", test_blindfold_audit_no_future_data),
        ("Lab/Variants: prior-up rule sees no future data", test_variant_condition_no_future_leak),
        ("Lab/Rewind: tick tape reproduces stored session", test_rewind_reproduces_stored_session),
        ("Report: print-ready HTML card renders with caveats", test_report_card_renders_and_caveats),
        ("Seasonality all days & DB JSON backup roundtrip", test_seasonality_all_days_and_backup_roundtrip),
    ]
    for name, fn in tests:
        check(name, fn)

    print(f"\nSummary: {_PASSED} passed, {_FAILED} failed (out of {len(tests)})")
    sys.exit(1 if _FAILED else 0)


if __name__ == "__main__":
    main()
