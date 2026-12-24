"""The live / replay strategy engine.

Runs the exact Revelio "Tokyo Fixing" rules:

  Trade 1  BUY  USD/JPY at 09:30 Tokyo, exit 09:55 Tokyo, 0.5% stop loss.
  Trade 2  SHORT USD/JPY at 09:55 Tokyo, exit 10:30 Tokyo, 0.5% stop loss.

Rules that are enforced deliberately:

* A price is only ever used if it was actually received. If no usable quote
  exists at a decision point the trade is recorded as missed / no_data with a
  data-quality warning - nothing is back-filled.
* If the app starts after a scheduled entry, that trade is marked MISSED
  (a late entry is only allowed inside a short grace window, and is flagged).
* All times are Asia/Tokyo; timestamps are stored as aware UTC.

Everything is virtual. No brokerage connection exists anywhere in this project.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from . import accounting
from . import calendar_utils as cal
from .config import DATA_DIR, PIP_SIZE_USDJPY, EnvConfig
from .market import MarketService
from .report import build_session_report
from . import storage

UTC = timezone.utc

STATE_NOT_SETTLEMENT = "NOT_SETTLEMENT"
STATE_WAITING = "WAITING_ENTRY"
STATE_T1_ACTIVE = "T1_ACTIVE"
STATE_T1_DONE = "T1_DONE"
STATE_T2_ACTIVE = "T2_ACTIVE"
STATE_COMPLETED = "SESSION_COMPLETED"
STATE_SKIPPED = "SESSION_SKIPPED"
STATE_UNAVAILABLE = "MARKET_DATA_UNAVAILABLE"

STATE_LABELS = {
    STATE_NOT_SETTLEMENT: "Not a settlement date",
    STATE_WAITING: "Waiting for 9:30 AM",
    STATE_T1_ACTIVE: "First trade active",
    STATE_T1_DONE: "First trade completed",
    STATE_T2_ACTIVE: "Second trade active",
    STATE_COMPLETED: "Session completed",
    STATE_SKIPPED: "Session skipped",
    STATE_UNAVAILABLE: "Market data unavailable",
}


def _new_trade(label: str, direction: str, schedule: dict[str, datetime]) -> dict[str, Any]:
    return {
        "label": label,
        "direction": direction,
        "status": "pending",
        "scheduled_entry": schedule["t1_entry" if label == "T1" else "t2_entry"].isoformat(),
        "scheduled_exit": schedule["t1_exit" if label == "T1" else "t2_exit"].isoformat(),
        "actual_entry": None,
        "actual_exit": None,
        "entry_mid": None,
        "entry_fill": None,
        "exit_mid": None,
        "exit_fill": None,
        "stop_price": None,
        "notional_usd": None,
        "units_usd": None,
        "gross_pl": None,
        "spread_cost": None,
        "slippage_cost": None,
        "commission": None,
        "net_pl": None,
        "exit_reason": None,
        "late_entry_seconds": 0,
        "data_gap_seconds": 0,
        "ticks_seen": 0,
        "notes": [],
    }


class Engine:
    def __init__(self, market: MarketService, cfg: EnvConfig, mode: str = "live") -> None:
        self.market = market
        self.cfg = cfg
        self.mode = mode
        self.session: dict[str, Any] | None = None
        self.state: str = STATE_NOT_SETTLEMENT
        self.state_detail: str = ""
        self._last_seen_ts: datetime | None = None
        self._last_tape_ts: datetime | None = None
        self._last_gap_warned = False
        self._last_step_now: datetime | None = None
        self._load_today()

    # ------------------------------------------------------------------ #
    # account
    # ------------------------------------------------------------------ #
    def account(self) -> dict[str, Any]:
        settings = storage.get_settings()
        starting = float(settings["starting_balance"])
        sessions = storage.list_sessions(mode=self.mode, limit=5000)
        completed = [s for s in sessions if s.get("state") == STATE_COMPLETED]
        total_net = sum(float(s.get("net_pl") or 0.0) for s in completed)
        total_gross = sum(float(s.get("gross_pl") or 0.0) for s in completed)
        total_costs = sum(float(s.get("costs") or 0.0) for s in completed)
        balance = starting + total_net
        wins = [s for s in completed if float(s.get("net_pl") or 0) > 0]
        losses = [s for s in completed if float(s.get("net_pl") or 0) < 0]
        flat = [s for s in completed if abs(float(s.get("net_pl") or 0)) < 1e-9]
        today = cal.tokyo_now(self.market.clock()).date().isoformat()
        today_pl = 0.0
        for s in sessions:
            if s.get("tokyo_date") == today and s.get("state") == STATE_COMPLETED:
                today_pl += float(s.get("net_pl") or 0.0)
        return {
            "mode": self.mode,
            "starting_balance": starting,
            "current_balance": balance,
            "today_pl": today_pl,
            "total_pl": total_net,
            "total_gross_pl": total_gross,
            "total_costs": total_costs,
            "return_pct": (total_net / starting * 100.0) if starting else 0.0,
            "sessions": len(completed),
            "winning_sessions": len(wins),
            "losing_sessions": len(losses),
            "flat_sessions": len(flat),
            "settings": settings,
        }

    # ------------------------------------------------------------------ #
    # persistence helpers
    # ------------------------------------------------------------------ #
    def _load_today(self) -> None:
        today = cal.tokyo_now(self.market.clock()).date().isoformat()
        existing = storage.get_session(self.mode, today)
        if existing and existing.get("state") not in (STATE_COMPLETED, STATE_SKIPPED):
            existing["resumed"] = True
            existing.setdefault("warnings", []).append(
                "Resumed after restart: the app was not running for part of this session."
            )
            self.session = existing
            self.state = existing.get("state", STATE_WAITING)
            self.state_detail = "Resumed after restart."

    def _save(self) -> None:
        if self.session:
            self.session["updated_at"] = datetime.now(UTC).isoformat()
            storage.save_session(self.session)
            self._last_save = datetime.now(UTC)

    def _maybe_save(self) -> None:
        """Throttled save: the step loop runs twice a second, the DB does not need to."""
        last = getattr(self, "_last_save", None)
        if last is None or (datetime.now(UTC) - last).total_seconds() >= 2.0:
            self._save()

    # ------------------------------------------------------------------ #
    # main step
    # ------------------------------------------------------------------ #
    def step(self, now: datetime | None = None) -> None:
        now = now or self.market.clock()
        self._last_step_now = now
        tokyo = now.astimezone(cal.TOKYO)
        today = tokyo.date()

        # A session left open when the Tokyo date rolled over can never be
        # completed truthfully - close it as interrupted, without inventing prices.
        if self.session and self.session["tokyo_date"] != today.isoformat():
            self._finalize(now, interrupted=True,
                           reason="Tokyo date changed before the session finished.")
            self.session = None

        if not cal.is_settlement_date(today):
            self.state = STATE_NOT_SETTLEMENT
            self.state_detail = (
                f"{today.isoformat()} is not a settlement date. "
                f"Next settlement date: {cal.next_settlement_date(today, include_today=False).isoformat()}."
            )
            return

        # Record the tick tape (feature 9) for the 09:20-10:40 Tokyo window.
        # One small insert per new tick; it does not block the state machine.
        self._record_tape(today)

        schedule = cal.session_schedule(today)
        holiday = self._holiday_reason(today)
        if holiday and not self.session:
            self.state = STATE_SKIPPED
            self.state_detail = holiday
            return

        settings = storage.get_settings()

        # --- before the first entry -------------------------------------- #
        if self.session is None and now < schedule["t1_entry"]:
            self.state = STATE_WAITING
            self.state_detail = "Waiting for the 09:30 Tokyo entry."
            return

        # --- open the session ------------------------------------------- #
        if self.session is None:
            self._open_session(now, today, schedule, settings)

        if self.session is None:
            return

        s = self.session
        t1, t2 = s["trades"][0], s["trades"][1]
        if s.get("state") in (STATE_COMPLETED, STATE_SKIPPED):
            self.state = s["state"]
            return

        # --- process any new price -------------------------------------- #
        self._consume_tick(now, settings, schedule)

        # --- trade 1 entry ---------------------------------------------- #
        if t1["status"] == "pending" and now >= schedule["t1_entry"]:
            if now >= schedule["t1_exit"]:
                self._miss(t1, "The 09:30-09:55 window had already closed when the app was running.",
                           "window_closed")
            elif now > schedule["t1_entry"] + timedelta(seconds=self.cfg.entry_grace_seconds):
                self._miss(t1, "The app started after the 09:30 entry; no truthful entry price was available.",
                           "late_start")
            else:
                self._enter(t1, "BUY", now, settings)

        # --- trade 1 exit + trade 2 entry -------------------------------- #
        if now >= schedule["t1_exit"]:
            if t1["status"] in ("open", "pending"):
                self._exit(t1, now, settings, scheduled_exit=True)
            if t2["status"] == "pending" and now < schedule["t2_exit"]:
                if now > schedule["t2_entry"] + timedelta(seconds=self.cfg.entry_grace_seconds):
                    self._miss(t2, "The 09:55 entry was missed (app not running at that time).",
                               "late_start")
                else:
                    self._enter(t2, "SHORT", now, settings)
            elif t2["status"] == "pending" and now >= schedule["t2_exit"]:
                self._miss(t2, "The 09:55-10:30 window had already closed.", "window_closed")

        # --- trade 2 exit ------------------------------------------------ #
        if now >= schedule["t2_exit"] and t2["status"] in ("open", "pending"):
            self._exit(t2, now, settings, scheduled_exit=True)

        # --- state label + finalise -------------------------------------- #
        if t2["status"] in ("closed", "stopped", "missed", "no_data"):
            if t1["status"] in ("closed", "stopped", "missed", "no_data"):
                self._finalize(now)
                return
        if t1["status"] == "open":
            self.state = STATE_T1_ACTIVE
            self.state_detail = "Virtual BUY is open since 09:30 Tokyo; it closes at 09:55."
        elif t2["status"] == "open":
            self.state = STATE_T2_ACTIVE
            self.state_detail = "Virtual SHORT is open since 09:55 Tokyo; it closes at 10:30."
        elif t1["status"] in ("closed", "stopped") and t2["status"] == "pending":
            self.state = STATE_T1_DONE
            self.state_detail = "Trade 1 is closed; waiting for the 09:55 short entry."
        elif s.get("state") in (STATE_COMPLETED, STATE_SKIPPED):
            self.state = s["state"]

        # keep the persisted session row in step with the live state label
        s["state"] = self.state
        self._maybe_save()

    # ------------------------------------------------------------------ #
    def _record_tape(self, today) -> None:
        """Append the tick the engine just received to the tick tape.

        Only inside 09:20-10:40 Asia/Tokyo on a settlement date, and only once
        per tick timestamp. The tape is what the Rewind tab plays back.
        """
        tick = self.market.tick()
        if tick is None:
            return
        tokyo_tick = tick.ts.astimezone(cal.TOKYO)
        minutes = tokyo_tick.hour * 60 + tokyo_tick.minute
        if not (9 * 60 + 20 <= minutes <= 10 * 60 + 40):
            return
        if self._last_tape_ts is not None and tick.ts == self._last_tape_ts:
            return
        self._last_tape_ts = tick.ts
        try:
            storage.record_tick(self.mode, tokyo_tick.date().isoformat(),
                                tick.ts.isoformat(), tick.price, tick.source)
        except Exception as exc:  # recording must never stop the strategy
            print(f"[tape] could not record tick: {exc!r}")

    # ------------------------------------------------------------------ #
    def _holiday_reason(self, d) -> str | None:
        holiday_file = DATA_DIR / "holidays.txt"
        if not holiday_file.exists():
            return None
        for line in holiday_file.read_text(encoding="utf-8").splitlines():
            entry = line.split("#", 1)[0].strip()
            if entry == d.isoformat():
                note = line.split("#", 1)[1].strip() if "#" in line else ""
                return f"{d.isoformat()} is listed as a market holiday" + (f" ({note})" if note else "") + "; session skipped."
        return None

    # ------------------------------------------------------------------ #
    def _open_session(self, now: datetime, today, schedule: dict[str, datetime],
                      settings: dict[str, Any]) -> None:
        account = self.account()
        session = {
            "id": str(uuid.uuid4()),
            "mode": self.mode,
            "tokyo_date": today.isoformat(),
            "settlement": True,
            "state": STATE_WAITING,
            "balance_before": account["current_balance"],
            "balance_after": None,
            "gross_pl": None,
            "costs": None,
            "net_pl": None,
            "created_at": datetime.now(UTC).isoformat(),
            "updated_at": datetime.now(UTC).isoformat(),
            "schedule": {k: v.isoformat() for k, v in schedule.items()},
            "trades": [_new_trade("T1", "BUY", schedule), _new_trade("T2", "SHORT", schedule)],
            "warnings": [],
            "report": None,
            "interrupted": False,
        }
        if self.mode == "replay":
            session["warnings"].append(
                "Replay session: prices came from replayed historical candles, not from the live market. "
                "The stop level is only checked at each candle close."
            )
        # If both windows are already gone, record an explicit skip.
        if now > schedule["t2_exit"]:
            session["warnings"].append("The app was not running during either trade window.")
            session["state"] = STATE_SKIPPED
            session["trades"][0]["status"] = "missed"
            session["trades"][1]["status"] = "missed"
            session["trades"][0]["notes"].append("Both windows had closed before the app started.")
            session["trades"][1]["notes"].append("Both windows had closed before the app started.")
            session["balance_after"] = session["balance_before"]
            session["gross_pl"] = 0.0
            session["costs"] = 0.0
            session["net_pl"] = 0.0
        self.session = session
        self.state = session["state"]
        self._save()

    # ------------------------------------------------------------------ #
    def _enter(self, trade: dict[str, Any], direction: str, now: datetime,
               settings: dict[str, Any]) -> None:
        price, ts, reason = self.market.price_for_trade()
        if price is None:
            self._miss(trade, f"No usable market price at the scheduled entry: {reason}", "no_price")
            return
        scheduled = datetime.fromisoformat(trade["scheduled_entry"])
        late = (ts - scheduled).total_seconds() if ts else 0.0
        if self.mode == "live" and late > self.cfg.entry_grace_seconds:
            self._miss(trade, f"The first quote after the scheduled entry was {int(late)}s late.", "late_quote")
            return

        spread_px = float(settings["spread_pips"]) * PIP_SIZE_USDJPY
        slip_px = float(settings["slippage_pips"]) * PIP_SIZE_USDJPY
        entry_fill = accounting.entry_fill_price(direction, price, spread_px, slip_px)

        notional_fraction = float(settings["notional_fraction"])
        balance = float(self.session["balance_before"]) if self.session else float(settings["starting_balance"])
        notional = min(balance * notional_fraction, balance)  # no leverage

        stop_pct = float(settings["stop_loss_pct"]) / 100.0
        stop = accounting.stop_price(direction, entry_fill, stop_pct)

        trade.update({
            "direction": direction,
            "status": "open",
            "actual_entry": ts.isoformat() if ts else now.isoformat(),
            "entry_mid": price,
            "entry_fill": entry_fill,
            "stop_price": stop,
            "notional_usd": notional,
            "units_usd": notional,
            "late_entry_seconds": max(0.0, late),
            "ticks_seen": 0,
            "data_gap_seconds": 0,
        })
        if late > 5:
            trade["notes"].append(
                f"Entry taken {int(late)}s after the scheduled time, at the price actually observed then."
            )
        if self.market.feed.is_replay:
            trade["notes"].append("Entry price came from replayed historical data.")
        self._last_seen_ts = ts
        self._save()

    # ------------------------------------------------------------------ #
    def _exit(self, trade: dict[str, Any], now: datetime, settings: dict[str, Any],
              scheduled_exit: bool, observed_price: float | None = None,
              observed_ts: datetime | None = None, reason: str = "scheduled") -> None:
        if observed_price is None:
            price, ts, why = self.market.price_for_trade()
            if price is None:
                trade["status"] = "no_data"
                trade["exit_reason"] = "no_price"
                trade["notes"].append(
                    f"No usable market price at the scheduled exit ({why}). "
                    "The trade is left unclosed rather than valued at an invented price."
                )
                self.session["warnings"].append(
                    f"{trade['label']}: exit price unavailable - trade not valued."
                )
                self._save()
                return
            observed_price, observed_ts = price, ts

        exit_mid = float(observed_price)
        entry_mid = float(trade["entry_mid"])
        notional = float(trade["notional_usd"])
        spread_px = float(settings["spread_pips"]) * PIP_SIZE_USDJPY
        slip_px = float(settings["slippage_pips"]) * PIP_SIZE_USDJPY
        commission = float(settings["commission_usd"])

        pnl = accounting.trade_pnl(trade["direction"], entry_mid, exit_mid, notional,
                                   spread_px, slip_px, commission)

        trade.update({
            "status": "stopped" if reason == "stop" else "closed",
            "actual_exit": (observed_ts or now).isoformat(),
            "exit_mid": exit_mid,
            "exit_fill": pnl["exit_fill"],
            "gross_pl": pnl["gross_pl"],
            "spread_cost": pnl["spread_cost"],
            "slippage_cost": pnl["slippage_cost"],
            "commission": pnl["commission"],
            "net_pl": pnl["net_pl"],
            "exit_reason": reason,
        })
        if reason == "stop":
            trade["notes"].append(
                f"0.5% stop loss triggered at the first observed price beyond the stop level "
                f"({exit_mid:.3f} vs stop {trade['stop_price']:.3f}). The fill is the observed price, "
                "not the stop price, because the data cannot establish a better fill."
            )
        if trade["data_gap_seconds"] > 60 and self.mode == "live":
            trade["notes"].append(
                f"Price feed had a gap of {int(trade['data_gap_seconds'])}s during this trade; "
                "the stop level could not be verified during that gap."
            )
            self.session["warnings"].append(
                f"{trade['label']}: {int(trade['data_gap_seconds'])}s data gap - stop level unverified."
            )
        self._save()

    # ------------------------------------------------------------------ #
    def _miss(self, trade: dict[str, Any], note: str, reason: str) -> None:
        trade["status"] = "missed"
        trade["exit_reason"] = reason
        trade["notes"].append(note)
        if self.session is not None:
            self.session["warnings"].append(f"{trade['label']}: {note}")
        self._save()

    # ------------------------------------------------------------------ #
    def _consume_tick(self, now: datetime, settings: dict[str, Any],
                      schedule: dict[str, datetime]) -> None:
        tick = self.market.tick()
        if tick is None or not self.session:
            return
        if self._last_seen_ts is not None and tick.ts == self._last_seen_ts:
            return
        gap = (tick.ts - self._last_seen_ts).total_seconds() if self._last_seen_ts else 0.0
        self._last_seen_ts = tick.ts
        for trade in self.session["trades"]:
            if trade["status"] != "open":
                continue
            trade["ticks_seen"] = int(trade.get("ticks_seen") or 0) + 1
            if gap > float(trade.get("data_gap_seconds") or 0):
                trade["data_gap_seconds"] = gap
            # stop-loss check on the observed price
            if self.mode == "live" and tick.age_seconds(now) > self.cfg.stale_after_seconds:
                continue
            stop = trade["stop_price"]
            if stop is None:
                continue
            if trade["direction"] == "BUY" and tick.price <= stop:
                self._exit(trade, now, settings, scheduled_exit=False,
                           observed_price=tick.price, observed_ts=tick.ts, reason="stop")
            elif trade["direction"] == "SHORT" and tick.price >= stop:
                self._exit(trade, now, settings, scheduled_exit=False,
                           observed_price=tick.price, observed_ts=tick.ts, reason="stop")

    # ------------------------------------------------------------------ #
    def _finalize(self, now: datetime, interrupted: bool = False, reason: str = "") -> None:
        s = self.session
        if not s or s.get("state") in (STATE_COMPLETED, STATE_SKIPPED):
            return
        trades = s["trades"]
        if all(t["status"] in ("missed", "no_data") for t in trades):
            s["state"] = STATE_SKIPPED
            s["balance_after"] = s["balance_before"]
            s["gross_pl"] = 0.0
            s["costs"] = 0.0
            s["net_pl"] = 0.0
        else:
            gross = sum(float(t.get("gross_pl") or 0.0) for t in trades)
            costs = sum(
                float(t.get("spread_cost") or 0.0) + float(t.get("slippage_cost") or 0.0)
                + float(t.get("commission") or 0.0)
                for t in trades
            )
            net = sum(float(t.get("net_pl") or 0.0) for t in trades)
            s["gross_pl"] = gross
            s["costs"] = costs
            s["net_pl"] = net
            s["balance_after"] = float(s["balance_before"]) + net
            s["state"] = STATE_COMPLETED
        if interrupted:
            s["interrupted"] = True
            s["warnings"].append(f"Session closed early: {reason}")
        s["report"] = build_session_report(s)
        s["closed_at"] = now.astimezone(cal.TOKYO).isoformat()
        self.state = s["state"]
        self.state_detail = "Session complete."
        self._save()

    # ------------------------------------------------------------------ #
    # view helpers
    # ------------------------------------------------------------------ #
    def _next_event(self, now: datetime) -> dict[str, Any] | None:
        tokyo = now.astimezone(cal.TOKYO)
        today = tokyo.date()
        if cal.is_settlement_date(today):
            schedule = cal.session_schedule(today)
            labels = {
                "t1_entry": "Trade 1 entry (BUY) 09:30",
                "t1_exit": "Trade 1 exit 09:55",
                "t2_entry": "Trade 2 entry (SHORT) 09:55",
                "t2_exit": "Trade 2 exit 10:30",
            }
            for key in ("t1_entry", "t1_exit", "t2_entry", "t2_exit"):
                when = schedule[key]
                if when > tokyo:
                    return {
                        "key": key,
                        "label": labels[key],
                        "at": when.isoformat(),
                        "seconds": (when - tokyo).total_seconds(),
                    }
        nxt = cal.next_settlement_date(today, include_today=False)
        when = cal.session_schedule(nxt)["t1_entry"]
        return {
            "key": "next_day",
            "label": f"Next settlement date {nxt.isoformat()} - trade 1 entry 09:30",
            "at": when.isoformat(),
            "seconds": (when - tokyo).total_seconds(),
        }

    def snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or self.market.clock()
        tokyo = now.astimezone(cal.TOKYO)
        today = tokyo.date()
        market = self.market.snapshot(now)
        settings = storage.get_settings()
        is_settlement = cal.is_settlement_date(today)
        s = self.session
        trades = s["trades"] if s else []
        unrealized = 0.0
        open_trade = None
        tick = self.market.tick()
        for t in trades:
            if t["status"] == "open" and tick is not None and t.get("entry_mid"):
                notional = float(t["notional_usd"] or 0.0)
                if t["direction"] == "BUY":
                    unrealized += notional * (tick.price - t["entry_mid"]) / tick.price
                else:
                    unrealized += notional * (t["entry_mid"] - tick.price) / tick.price
                open_trade = t
        state = self.state
        if state == STATE_WAITING and market["status"] == "UNAVAILABLE":
            state = STATE_UNAVAILABLE
        return {
            "mode": self.mode,
            "state": state,
            "state_label": STATE_LABELS.get(state, state),
            "state_detail": self.state_detail,
            "tokyo_time": tokyo.isoformat(),
            "tokyo_date": today.isoformat(),
            "settlement": {
                "is_settlement_date": is_settlement,
                "description": cal.describe_settlement(today),
                "schedule": (
                    {k: v.isoformat() for k, v in cal.session_schedule(today).items()}
                    if is_settlement else None
                ),
                "next_settlement": cal.next_settlement_date(
                    today, include_today=not is_settlement).isoformat(),
            },
            "countdown": self._next_event(now),
            "market": market,
            "account": self.account(),
            "session": s,
            "trades": trades,
            "unrealized_pl": unrealized,
            "open_trade": open_trade,
            "settings": settings,
            "warnings": (s or {}).get("warnings", []),
        }
