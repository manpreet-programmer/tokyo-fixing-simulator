"""Live / replay state machine for Tokyo Fixing Sim.

States:
    NOT_SETTLEMENT · WAITING_ENTRY · T1_ACTIVE · T1_CLOSED · T2_ACTIVE ·
    SESSION_COMPLETED · SESSION_SKIPPED · MARKET_DATA_UNAVAILABLE
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.accounting import (
    calculate_trade_pl,
    calculate_unrealised_pl,
    compute_notional_usd,
    compute_stop_price,
    entry_fill_price,
)
from app.calendar_utils import (
    get_settlement_info,
    is_in_record_window,
    jst_dt,
    load_holidays,
    next_settlement_date,
    session_schedule,
)
from app.config import (
    HOLIDAYS_PATH,
    IST,
    JST,
    T1_ENTRY_HM,
    T1_EXIT_HM,
    T2_ENTRY_HM,
    T2_EXIT_HM,
    UTC,
)
from app.market import Quote
from app.report import build_session_report
from app.storage import Storage

STATE_NOT_SETTLEMENT = "NOT_SETTLEMENT"
STATE_WAITING_ENTRY = "WAITING_ENTRY"
STATE_T1_ACTIVE = "T1_ACTIVE"
STATE_T1_CLOSED = "T1_CLOSED"
STATE_T2_ACTIVE = "T2_ACTIVE"
STATE_SESSION_COMPLETED = "SESSION_COMPLETED"
STATE_SESSION_SKIPPED = "SESSION_SKIPPED"
STATE_MARKET_DATA_UNAVAILABLE = "MARKET_DATA_UNAVAILABLE"


def _new_trade(trade_id: int, label: str, side: str, sched: dict[str, str]) -> dict:
    prefix = "t1" if trade_id == 1 else "t2"
    return {
        "id": trade_id,
        "label": label,
        "side": side,
        "status": "PENDING",
        "scheduled_entry_utc": sched[f"{prefix}_entry_utc"],
        "scheduled_exit_utc": sched[f"{prefix}_exit_utc"],
        "scheduled_entry_jst": sched[f"{prefix}_entry_jst"],
        "scheduled_exit_jst": sched[f"{prefix}_exit_jst"],
        "scheduled_entry_ist": sched[f"{prefix}_entry_ist"],
        "scheduled_exit_ist": sched[f"{prefix}_exit_ist"],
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
        "unrealised": None,
    }


def _build_blank_session(
    mode: str,
    tokyo_date_str: str,
    d: date,
    balance_before: float,
    is_synthetic: bool,
    rolled_from_weekend: bool,
    nominal_dates: tuple[str, ...],
) -> dict:
    sched = session_schedule(d)
    return {
        "mode": mode,
        "tokyo_date": tokyo_date_str,
        "state": STATE_WAITING_ENTRY,
        "balance_before": balance_before,
        "balance_after": balance_before,
        "gross_pl": 0.0,
        "costs": 0.0,
        "net_pl": 0.0,
        "schedule": sched,
        "nominal_dates": list(nominal_dates),
        "rolled_from_weekend": rolled_from_weekend,
        "is_synthetic": is_synthetic,
        "skip_reason": None,
        "interrupted": False,
        "warnings": [],
        "trades": [
            _new_trade(1, "Trade 1", "LONG", sched),
            _new_trade(2, "Trade 2", "SHORT", sched),
        ],
        "report": None,
        "notes": "",
    }


class TradingEngine:
    """Deterministic step-driven state machine persisted to SQLite on every transition."""

    def __init__(
        self,
        storage: Storage,
        mode: str = "live",
        stale_threshold_s: int = 180,
        entry_grace_s: int = 120,
        holidays_path: Path | None = None,
        record_ticks: bool = True,
    ) -> None:
        self.storage = storage
        self.mode = mode
        self.stale_threshold_s = stale_threshold_s
        self.entry_grace_s = entry_grace_s
        self.holidays_path = holidays_path or HOLIDAYS_PATH
        self.record_ticks = record_ticks

        self.current_state: str = STATE_NOT_SETTLEMENT
        self.current_session: dict | None = None
        self.last_events: list[dict[str, Any]] = []
        self._emitted_stale_for_date: str | None = None
        self._emitted_started_for_date: str | None = None

    def _emit(self, event_type: str, message: str, now_utc: datetime) -> None:
        evt = {
            "type": event_type,
            "message": message,
            "ts_utc": now_utc.isoformat(),
        }
        self.last_events.append(evt)
        if len(self.last_events) > 50:
            self.last_events = self.last_events[-50:]

    def pop_events(self) -> list[dict[str, Any]]:
        evts = list(self.last_events)
        self.last_events.clear()
        return evts

    def _close_interrupted_prior_sessions(
        self, today_str: str, now_utc: datetime
    ) -> None:
        """Close any unfinished session from an earlier Tokyo date as interrupted."""
        for sess in self.storage.list_sessions(mode=self.mode):
            if sess["tokyo_date"] >= today_str:
                continue
            if sess["state"] in (STATE_SESSION_COMPLETED, STATE_SESSION_SKIPPED):
                continue
            sess["interrupted"] = True
            sess["warnings"].append(
                "Session interrupted: Tokyo date rolled over while the app was off. "
                "Open trades were not valued at fabricated prices."
            )
            any_closed = False
            for t in sess.get("trades", []):
                if t.get("status") == "CLOSED":
                    any_closed = True
                elif t.get("status") == "OPEN":
                    t["status"] = "INTERRUPTED"
                    t["reason"] = (
                        "Tokyo date rolled over before a fresh exit quote arrived. "
                        "No exit price was invented; P/L is excluded from balance."
                    )
                    t["unrealised"] = None
                elif t.get("status") == "PENDING":
                    t["status"] = "MISSED"
                    t["reason"] = "App was offline during the scheduled window."
            self._recompute_session_totals(sess)
            if any_closed:
                sess["state"] = STATE_SESSION_COMPLETED
            else:
                sess["state"] = STATE_SESSION_SKIPPED
                sess["skip_reason"] = "Interrupted before any trade completed."
            sess["report"] = build_session_report(sess)
            sess["updated_at"] = now_utc.isoformat()
            self.storage.upsert_session(sess)
            self._emit(
                "session_interrupted",
                f"Session {sess['tokyo_date']} closed as interrupted after date rollover.",
                now_utc,
            )

    def _recompute_session_totals(self, sess: dict) -> None:
        closed = [t for t in sess["trades"] if t.get("status") == "CLOSED"]
        gross = sum(float(t.get("gross_pl", 0.0)) for t in closed)
        costs = sum(float(t.get("total_costs", 0.0)) for t in closed)
        net = gross - costs
        sess["gross_pl"] = gross
        sess["costs"] = costs
        sess["net_pl"] = net
        sess["balance_after"] = float(sess["balance_before"]) + net

    def _is_quote_fresh(self, quote: Quote | None, now_utc: datetime) -> tuple[bool, float | None]:
        if quote is None or quote.price is None or quote.ts is None or quote.price <= 0:
            return False, None
        age_s = (now_utc - quote.ts).total_seconds()
        if age_s > self.stale_threshold_s:
            return False, age_s
        if age_s < -30:
            # Quote timestamp far in the future — untrustworthy
            return False, age_s
        return True, max(0.0, age_s)

    def _open_trade(
        self,
        trade: dict,
        quote: Quote,
        balance_for_sizing: float,
        settings: dict[str, float],
        now_utc: datetime,
        sched_entry_utc: datetime,
    ) -> None:
        notional = compute_notional_usd(
            balance_for_sizing, settings["notional_fraction"]
        )
        ef = entry_fill_price(
            trade["side"],
            quote.price,  # type: ignore[arg-type]
            settings["spread_pips"],
            settings["slippage_pips"],
        )
        stop = compute_stop_price(trade["side"], ef, settings["stop_loss_pct"])
        late_s = max(0.0, (now_utc - sched_entry_utc).total_seconds())

        trade["status"] = "OPEN"
        trade["entry_ts"] = now_utc.isoformat()
        trade["entry_quote_ts"] = quote.ts.isoformat() if quote.ts else None
        trade["entry_mid"] = float(quote.price)  # type: ignore[arg-type]
        trade["entry_fill"] = ef
        trade["stop_price"] = stop
        trade["notional_usd"] = notional
        trade["units"] = notional
        trade["late_note"] = (
            f"Entered {int(round(late_s))} s after scheduled time."
            if late_s >= 1.0
            else None
        )

    def _close_trade(
        self,
        trade: dict,
        quote: Quote,
        settings: dict[str, float],
        now_utc: datetime,
        exit_reason: str,
        stop_fill_note: str | None = None,
        late_note: str | None = None,
    ) -> None:
        pl = calculate_trade_pl(
            side=trade["side"],
            notional_usd=float(trade["notional_usd"]),
            entry_mid=float(trade["entry_mid"]),
            exit_mid=float(quote.price),  # type: ignore[arg-type]
            spread_pips=settings["spread_pips"],
            slippage_pips=settings["slippage_pips"],
            commission_usd=settings["commission"],
        )
        trade.update(pl.to_dict())
        trade["status"] = "CLOSED"
        trade["exit_ts"] = now_utc.isoformat()
        trade["exit_quote_ts"] = quote.ts.isoformat() if quote.ts else None
        trade["exit_reason"] = exit_reason
        trade["stop_fill_note"] = stop_fill_note
        if late_note:
            trade["late_note"] = (
                f"{trade['late_note']} {late_note}".strip()
                if trade.get("late_note")
                else late_note
            )
        trade["unrealised"] = None

    def step(self, now_utc: datetime, quote: Quote | None) -> dict:
        """Advance the state machine once using current UTC time and latest quote."""
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)
        else:
            now_utc = now_utc.astimezone(UTC)

        now_jst = now_utc.astimezone(JST)
        today_d = now_jst.date()
        today_str = today_d.isoformat()
        settings = self.storage.get_settings()
        holidays = load_holidays(self.holidays_path)

        # Handle rollover of any unfinished prior-day session
        self._close_interrupted_prior_sessions(today_str, now_utc)

        info = get_settlement_info(today_d, holidays=holidays)
        quote_fresh, quote_age_s = self._is_quote_fresh(quote, now_utc)
        quote_unavailable = quote is None or quote.price is None or quote.ts is None

        # Record tick tape during 09:20–10:40 JST only
        if (
            self.record_ticks
            and quote is not None
            and quote.price is not None
            and is_in_record_window(now_utc)
            and quote_fresh
        ):
            self.storage.record_tick(
                session_date=today_str,
                ts_utc_iso=now_utc.isoformat(),
                price=quote.price,
                source=quote.source,
            )

        # Non-settlement day
        if info is None:
            self.current_session = None
            if quote_unavailable and quote is not None and quote.source == "none":
                self.current_state = STATE_MARKET_DATA_UNAVAILABLE
            else:
                self.current_state = STATE_NOT_SETTLEMENT
            return {
                "state": self.current_state,
                "tokyo_date": today_str,
                "is_settlement": False,
                "session": None,
            }

        # Holiday settlement date -> persist SESSION_SKIPPED
        if info.is_holiday:
            existing = self.storage.get_session(self.mode, today_str)
            if existing is None:
                bal = self.storage.compute_balance(
                    self.mode, settings["starting_balance"]
                )
                sess = _build_blank_session(
                    mode=self.mode,
                    tokyo_date_str=today_str,
                    d=today_d,
                    balance_before=bal,
                    is_synthetic=bool(quote and quote.is_synthetic),
                    rolled_from_weekend=info.rolled_from_weekend,
                    nominal_dates=info.nominal_dates,
                )
                sess["state"] = STATE_SESSION_SKIPPED
                sess["skip_reason"] = info.holiday_reason
                for t in sess["trades"]:
                    t["status"] = "MISSED"
                    t["reason"] = info.holiday_reason
                sess["report"] = build_session_report(sess)
                sess["updated_at"] = now_utc.isoformat()
                existing = self.storage.upsert_session(sess)
            self.current_session = existing
            self.current_state = STATE_SESSION_SKIPPED
            return {
                "state": self.current_state,
                "tokyo_date": today_str,
                "is_settlement": True,
                "session": existing,
            }

        # Settlement day: load existing session (resume on restart) or create blank
        existing = self.storage.get_session(self.mode, today_str)
        dirty = False
        if existing is not None:
            sess = existing
        else:
            bal = self.storage.compute_balance(self.mode, settings["starting_balance"])
            sess = _build_blank_session(
                mode=self.mode,
                tokyo_date_str=today_str,
                d=today_d,
                balance_before=bal,
                is_synthetic=bool(quote and quote.is_synthetic),
                rolled_from_weekend=info.rolled_from_weekend,
                nominal_dates=info.nominal_dates,
            )

        # Already finished?
        if sess["state"] in (STATE_SESSION_COMPLETED, STATE_SESSION_SKIPPED):
            self.current_session = sess
            self.current_state = sess["state"]
            return {
                "state": self.current_state,
                "tokyo_date": today_str,
                "is_settlement": True,
                "session": sess,
            }

        t1_entry_utc = jst_dt(today_d, T1_ENTRY_HM)
        t1_exit_utc = jst_dt(today_d, T1_EXIT_HM)
        t2_entry_utc = jst_dt(today_d, T2_ENTRY_HM)
        t2_exit_utc = jst_dt(today_d, T2_EXIT_HM)

        t1, t2 = sess["trades"][0], sess["trades"][1]

        # Warn once if stale during active window
        if (
            quote is not None
            and quote.price is not None
            and not quote_fresh
            and t1_entry_utc <= now_utc <= t2_exit_utc
            and self._emitted_stale_for_date != today_str
        ):
            self._emitted_stale_for_date = today_str
            self._emit(
                "feed_stale",
                f"Quote is STALE ({int(round(quote_age_s or 0))} s old). Not used to open or close trades.",
                now_utc,
            )

        # Emit session_started once entering the active window
        if (
            now_utc >= t1_entry_utc
            and self._emitted_started_for_date != today_str
        ):
            self._emitted_started_for_date = today_str
            self._emit(
                "session_started",
                f"Tokyo fixing session started for {today_str}.",
                now_utc,
            )

        # Before 09:30 JST
        if now_utc < t1_entry_utc:
            if quote_unavailable:
                self.current_state = STATE_MARKET_DATA_UNAVAILABLE
            else:
                self.current_state = STATE_WAITING_ENTRY
            self.current_session = sess
            return {
                "state": self.current_state,
                "tokyo_date": today_str,
                "is_settlement": True,
                "session": sess,
            }

        # ── Trade 1: BUY 09:30 → 09:55 ──────────────────────────────────────
        if t1["status"] == "PENDING":
            late_s = (now_utc - t1_entry_utc).total_seconds()
            if now_utc < t1_exit_utc:
                if quote_fresh and late_s <= self.entry_grace_s:
                    self._open_trade(
                        t1,
                        quote,  # type: ignore[arg-type]
                        float(sess["balance_before"]),
                        settings,
                        now_utc,
                        t1_entry_utc,
                    )
                    sess["state"] = STATE_T1_ACTIVE
                    dirty = True
                    self._emit(
                        "t1_opened",
                        f"Trade 1 BUY opened at USD/JPY {t1['entry_fill']:.3f}.",
                        now_utc,
                    )
                elif late_s > self.entry_grace_s:
                    t1["status"] = "MISSED"
                    if quote_unavailable:
                        t1["reason"] = (
                            "No market data quote available within 120 s of 09:30 JST. Never back-filled."
                        )
                    elif not quote_fresh:
                        t1["reason"] = (
                            f"Latest quote was stale ({int(round(quote_age_s or 0))} s old) past the 120 s entry window. Never back-filled."
                        )
                    else:
                        t1["reason"] = (
                            "App was not running within 120 s of 09:30 JST. Never back-filled."
                        )
                    sess["state"] = STATE_T1_CLOSED
                    dirty = True
                    self._emit("entry_missed", f"Trade 1 missed: {t1['reason']}", now_utc)
            else:
                t1["status"] = "MISSED"
                t1["reason"] = (
                    "Passed 09:55 JST without a fresh quote inside the 120 s entry window. Never back-filled."
                )
                sess["state"] = STATE_T1_CLOSED
                dirty = True
                self._emit("entry_missed", f"Trade 1 missed: {t1['reason']}", now_utc)

        if t1["status"] == "OPEN":
            if quote_fresh and quote is not None and quote.price is not None:
                if now_utc < t1_exit_utc and quote.price <= float(t1["stop_price"]):
                    stop_note = (
                        f"Closed at first observed price beyond stop "
                        f"(USD/JPY {quote.price:.3f}; stop level was {float(t1['stop_price']):.3f}, "
                        "not exact stop price)."
                    )
                    self._close_trade(
                        t1,
                        quote,
                        settings,
                        now_utc,
                        exit_reason="STOP_LOSS",
                        stop_fill_note=stop_note,
                    )
                    sess["state"] = STATE_T1_CLOSED
                    dirty = True
                    self._emit(
                        "t1_stopped",
                        f"Trade 1 stopped out at USD/JPY {quote.price:.3f}.",
                        now_utc,
                    )
                elif now_utc >= t1_exit_utc:
                    exit_late_s = (now_utc - t1_exit_utc).total_seconds()
                    is_late = exit_late_s > self.entry_grace_s
                    late_note = (
                        f"Closed {int(round(exit_late_s))} s late at first fresh quote."
                        if exit_late_s >= 1.0
                        else None
                    )
                    if is_late:
                        sess["warnings"].append(
                            f"Trade 1 closed late ({int(round(exit_late_s))} s after 09:55 JST) using the first fresh observed quote."
                        )
                    self._close_trade(
                        t1,
                        quote,
                        settings,
                        now_utc,
                        exit_reason="LATE_EXIT" if is_late else "TIME_EXIT",
                        late_note=late_note,
                    )
                    sess["state"] = STATE_T1_CLOSED
                    dirty = True
                    self._emit(
                        "t1_closed",
                        f"Trade 1 closed at USD/JPY {t1['exit_fill']:.3f}.",
                        now_utc,
                    )
                else:
                    t1["unrealised"] = calculate_unrealised_pl(
                        side=t1["side"],
                        notional_usd=float(t1["notional_usd"]),
                        entry_mid=float(t1["entry_mid"]),
                        current_mid=float(quote.price),
                        spread_pips=settings["spread_pips"],
                        slippage_pips=settings["slippage_pips"],
                        commission_usd=settings["commission"],
                    )
            else:
                t1["unrealised"] = None

        # ── Trade 2: SHORT 09:55 → 10:30 ────────────────────────────────────
        if t1["status"] in ("CLOSED", "MISSED") and t2["status"] == "PENDING":
            if now_utc >= t2_entry_utc:
                late_s = (now_utc - t2_entry_utc).total_seconds()
                if now_utc < t2_exit_utc:
                    if quote_fresh and late_s <= self.entry_grace_s:
                        bal_after_t1 = float(sess["balance_before"]) + (
                            float(t1["net_pl"]) if t1["status"] == "CLOSED" else 0.0
                        )
                        self._open_trade(
                            t2,
                            quote,  # type: ignore[arg-type]
                            bal_after_t1,
                            settings,
                            now_utc,
                            t2_entry_utc,
                        )
                        sess["state"] = STATE_T2_ACTIVE
                        dirty = True
                        self._emit(
                            "t2_opened",
                            f"Trade 2 SHORT opened at USD/JPY {t2['entry_fill']:.3f}.",
                            now_utc,
                        )
                    elif late_s > self.entry_grace_s:
                        t2["status"] = "MISSED"
                        if quote_unavailable:
                            t2["reason"] = (
                                "No market data quote available within 120 s of 09:55 JST. Never back-filled."
                            )
                        elif not quote_fresh:
                            t2["reason"] = (
                                f"Latest quote was stale ({int(round(quote_age_s or 0))} s old) past the 120 s entry window. Never back-filled."
                            )
                        else:
                            t2["reason"] = (
                                "App was not running within 120 s of 09:55 JST. Never back-filled."
                            )
                        dirty = True
                        self._emit("entry_missed", f"Trade 2 missed: {t2['reason']}", now_utc)
                else:
                    t2["status"] = "MISSED"
                    t2["reason"] = (
                        "Passed 10:30 JST without a fresh quote inside the 120 s entry window. Never back-filled."
                    )
                    dirty = True
                    self._emit("entry_missed", f"Trade 2 missed: {t2['reason']}", now_utc)

        if t2["status"] == "OPEN":
            if quote_fresh and quote is not None and quote.price is not None:
                if now_utc < t2_exit_utc and quote.price >= float(t2["stop_price"]):
                    stop_note = (
                        f"Closed at first observed price beyond stop "
                        f"(USD/JPY {quote.price:.3f}; stop level was {float(t2['stop_price']):.3f}, "
                        "not exact stop price)."
                    )
                    self._close_trade(
                        t2,
                        quote,
                        settings,
                        now_utc,
                        exit_reason="STOP_LOSS",
                        stop_fill_note=stop_note,
                    )
                    dirty = True
                    self._emit(
                        "t2_stopped",
                        f"Trade 2 stopped out at USD/JPY {quote.price:.3f}.",
                        now_utc,
                    )
                elif now_utc >= t2_exit_utc:
                    exit_late_s = (now_utc - t2_exit_utc).total_seconds()
                    is_late = exit_late_s > self.entry_grace_s
                    late_note = (
                        f"Closed {int(round(exit_late_s))} s late at first fresh quote."
                        if exit_late_s >= 1.0
                        else None
                    )
                    if is_late:
                        sess["warnings"].append(
                            f"Trade 2 closed late ({int(round(exit_late_s))} s after 10:30 JST) using the first fresh observed quote."
                        )
                    self._close_trade(
                        t2,
                        quote,
                        settings,
                        now_utc,
                        exit_reason="LATE_EXIT" if is_late else "TIME_EXIT",
                        late_note=late_note,
                    )
                    dirty = True
                    self._emit(
                        "t2_closed",
                        f"Trade 2 closed at USD/JPY {t2['exit_fill']:.3f}.",
                        now_utc,
                    )
                else:
                    t2["unrealised"] = calculate_unrealised_pl(
                        side=t2["side"],
                        notional_usd=float(t2["notional_usd"]),
                        entry_mid=float(t2["entry_mid"]),
                        current_mid=float(quote.price),
                        spread_pips=settings["spread_pips"],
                        slippage_pips=settings["slippage_pips"],
                        commission_usd=settings["commission"],
                    )
            else:
                t2["unrealised"] = None

        # ── Finalize if both trades reached terminal state ──────────────────
        if t1["status"] in ("CLOSED", "MISSED") and t2["status"] in ("CLOSED", "MISSED"):
            self._recompute_session_totals(sess)
            if t1["status"] == "MISSED" and t2["status"] == "MISSED":
                sess["state"] = STATE_SESSION_SKIPPED
                sess["skip_reason"] = (
                    "No usable fresh USD/JPY quotes arrived during either entry window."
                )
            else:
                sess["state"] = STATE_SESSION_COMPLETED
            sess["report"] = build_session_report(sess)
            dirty = True
            self._emit(
                "session_completed",
                f"Session {today_str} finished ({sess['state']}).",
                now_utc,
            )

        # Determine externally reported state
        if sess["state"] in (STATE_SESSION_COMPLETED, STATE_SESSION_SKIPPED):
            display_state = sess["state"]
        elif t2["status"] == "OPEN":
            display_state = STATE_T2_ACTIVE
        elif t1["status"] == "OPEN":
            display_state = STATE_T1_ACTIVE
        elif t1["status"] in ("CLOSED", "MISSED") and t2["status"] == "PENDING":
            display_state = (
                STATE_MARKET_DATA_UNAVAILABLE
                if quote_unavailable and now_utc >= t2_entry_utc
                else STATE_T1_CLOSED
            )
        elif quote_unavailable and t1["status"] == "PENDING":
            display_state = STATE_MARKET_DATA_UNAVAILABLE
        else:
            display_state = STATE_WAITING_ENTRY

        if dirty:
            self._recompute_session_totals(sess)
            if sess["state"] not in (STATE_SESSION_COMPLETED, STATE_SESSION_SKIPPED):
                sess["state"] = display_state
            sess["updated_at"] = now_utc.isoformat()
            sess = self.storage.upsert_session(sess)

        self.current_session = sess
        self.current_state = display_state
        return {
            "state": display_state,
            "tokyo_date": today_str,
            "is_settlement": True,
            "session": sess,
        }


def build_now_strip(
    now_utc: datetime,
    state: str,
    quote_status: dict,
    holidays_path: Path | None = None,
    tz_choice: str = "IST",
) -> dict:
    """Build the single plain-English 'Now strip' sentence and upcoming event metadata."""
    now_jst = now_utc.astimezone(JST)
    holidays = load_holidays(holidays_path)
    info = get_settlement_info(now_jst.date(), holidays=holidays)

    zone_map = {"TOKYO": JST, "JST": JST, "IST": IST, "UTC": UTC}
    tz_key = tz_choice.upper()
    tz_obj = zone_map.get(tz_key, IST)
    zone_label = "JST" if tz_obj == JST else ("IST" if tz_obj == IST else "UTC")

    if info and not info.is_holiday:
        sched = session_schedule(now_jst.date())
        e1 = datetime.fromisoformat(sched["t1_entry_utc"])
        x1 = datetime.fromisoformat(sched["t1_exit_utc"])
        x2 = datetime.fromisoformat(sched["t2_exit_utc"])
        fmt = lambda dt: dt.astimezone(tz_obj).strftime("%H:%M")

        if now_utc < e1:
            next_label = "buy"
            next_utc = e1.isoformat()
        elif now_utc < x1 and state not in (STATE_SESSION_COMPLETED, STATE_SESSION_SKIPPED):
            next_label = "sell & short"
            next_utc = x1.isoformat()
        elif now_utc < x2 and state not in (STATE_SESSION_COMPLETED, STATE_SESSION_SKIPPED):
            next_label = "cover"
            next_utc = x2.isoformat()
        else:
            nxt = next_settlement_date(now_jst.date(), holidays=holidays, include_today=False)
            nxt_utc = jst_dt(nxt.tokyo_date, T1_ENTRY_HM)
            return {
                "headline": f"Today's session ({now_jst.date().isoformat()}) is done. Next trading day: {nxt.iso_date} at {fmt(nxt_utc)} {zone_label}.",
                "next_event_label": f"Next buy ({nxt.iso_date})",
                "next_event_utc": nxt_utc.isoformat(),
                "is_trading_day": True,
                "zone_label": zone_label,
                "schedule": sched,
            }

        extra = ""
        if quote_status["badge"] == "UNAVAILABLE":
            extra = " Market data unavailable — add TWELVEDATA_API_KEY to .env and restart."
        elif quote_status["badge"] == "STALE":
            extra = " Feed is stale; no trade opens or closes on stale quotes."

        return {
            "headline": (
                f"Trading day. Buy at {fmt(e1)}, sell {fmt(x1)}, short {fmt(x1)}, "
                f"cover {fmt(x2)} {zone_label}. Next: {next_label}.{extra}"
            ),
            "next_event_label": next_label,
            "next_event_utc": next_utc,
            "is_trading_day": True,
            "zone_label": zone_label,
            "schedule": sched,
        }

    nxt = next_settlement_date(now_jst.date(), holidays=holidays, include_today=False)
    nxt_utc = jst_dt(nxt.tokyo_date, T1_ENTRY_HM)
    nxt_sched = session_schedule(nxt.tokyo_date)
    prefix = (
        f"Today is a skipped holiday ({info.holiday_reason})."
        if info and info.is_holiday
        else "Not a settlement day."
    )
    return {
        "headline": (
            f"{prefix} Next trading day: {nxt.iso_date} "
            f"(buy {nxt_utc.astimezone(tz_obj).strftime('%H:%M')} {zone_label} / 09:30 JST)."
        ),
        "next_event_label": f"Buy ({nxt.iso_date})",
        "next_event_utc": nxt_utc.isoformat(),
        "is_trading_day": False,
        "zone_label": zone_label,
        "schedule": nxt_sched,
    }
