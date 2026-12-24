"""Market data layer.

Three providers, all behind the same small interface:

* TwelveDataFeed  - real USD/JPY quotes from Twelve Data over REST polling or
                    their WebSocket. Never invents a price: on failure it reports
                    the failure and keeps the last known quote with its timestamp.
* ReplayFeed      - replays a local CSV of real historical prices at speed so the
                    live state machine can be exercised. Loudly labelled REPLAY.
* NullFeed        - no feed configured. The app reports "market data unavailable".

A Tick always carries the provider timestamp, so the UI can show how old the
price is instead of pretending it is current.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from . import calendar_utils as cal
from .config import EnvConfig
from .csvdata import Candle, load_candles

UTC = timezone.utc

TD_QUOTE_URL = "https://api.twelvedata.com/quote"
TD_WS_URL = "wss://ws.twelvedata.com/v1/quotes/price"


@dataclass
class Tick:
    price: float
    ts: datetime                  # provider timestamp of this price (UTC, aware)
    received_at: datetime
    source: str
    transport: str
    bid: float | None = None
    ask: float | None = None
    prev_close: float | None = None
    synthetic: bool = False

    def age_seconds(self, now: datetime | None = None) -> float:
        ref = now or datetime.now(UTC)
        return max(0.0, (ref - self.ts).total_seconds())


class BaseFeed:
    name = "none"
    transport = "none"
    is_replay = False
    requires_key = False

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._tick: Tick | None = None
        self._last_error: str | None = None
        self._last_error_at: datetime | None = None
        self._consecutive_failures = 0
        self._requests = 0
        self._successes = 0
        self._connected = False
        self._started_at: datetime | None = None
        self._notes: list[str] = []

    # -- lifecycle ---------------------------------------------------------- #
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._started_at = datetime.now(UTC)
        self._thread = threading.Thread(target=self._run, name=f"feed-{self.name}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def restart(self) -> None:
        self.stop()
        with self._lock:
            self._last_error = None
            self._consecutive_failures = 0
        self.start()

    def clock(self) -> datetime:
        return datetime.now(UTC)

    # -- state -------------------------------------------------------------- #
    def current(self) -> Tick | None:
        with self._lock:
            return self._tick

    def set_tick(self, tick: Tick) -> None:
        with self._lock:
            self._tick = tick
            self._connected = True
            self._successes += 1
            self._consecutive_failures = 0
            self._last_error = None

    def set_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message
            self._last_error_at = datetime.now(UTC)
            self._consecutive_failures += 1
            if self._consecutive_failures >= 3:
                self._connected = False

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        with self._lock:
            tick = self._tick
            payload = {
                "provider": self.name,
                "transport": self.transport,
                "connected": self._connected,
                "error": self._last_error,
                "error_at": self._last_error_at.isoformat() if self._last_error_at else None,
                "consecutive_failures": self._consecutive_failures,
                "requests": self._requests,
                "successes": self._successes,
                "is_replay": self.is_replay,
                "started_at": self._started_at.isoformat() if self._started_at else None,
                "notes": list(self._notes),
                "price": tick.price if tick else None,
                "price_ts": tick.ts.isoformat() if tick else None,
                "received_at": tick.received_at.isoformat() if tick else None,
                "bid": tick.bid if tick else None,
                "ask": tick.ask if tick else None,
                "prev_close": tick.prev_close if tick else None,
                "synthetic": tick.synthetic if tick else False,
                "has_bid_ask": bool(tick and tick.bid is not None and tick.ask is not None),
            }
        return payload

    def _run(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# Twelve Data
# --------------------------------------------------------------------------- #
class TwelveDataFeed(BaseFeed):
    name = "Twelve Data"
    requires_key = True

    def __init__(self, cfg: EnvConfig, hot_window: Callable[[], bool]) -> None:
        super().__init__()
        self.cfg = cfg
        self._hot_window = hot_window
        self.transport = "websocket" if cfg.td_transport == "ws" else "rest-poll"
        if not cfg.td_api_key:
            self._notes.append(
                "No TWELVEDATA_API_KEY set. The app will not show prices until a key is configured."
            )
        else:
            self._notes.append(
                "Twelve Data does not state a delay for this symbol on the free plan. "
                "The quote timestamp is displayed so any delay is visible."
            )

    # -- REST polling ------------------------------------------------------- #
    def _run(self) -> None:
        if self.cfg.td_transport == "ws":
            self._run_ws()
            return
        backoff = self.cfg.reconnect_backoff_seconds
        while not self._stop.is_set():
            if not self.cfg.td_api_key:
                self.set_error("No API key configured (TWELVEDATA_API_KEY).")
                self._stop.wait(30)
                continue
            ok = self._fetch_quote()
            if ok:
                backoff = self.cfg.reconnect_backoff_seconds
                wait = self.cfg.poll_fast_seconds if self._hot_window() else self.cfg.poll_idle_seconds
            else:
                wait = min(self.cfg.max_backoff_seconds, backoff)
                backoff = min(self.cfg.max_backoff_seconds, backoff * 2)
            self._stop.wait(max(1, wait))

    def _fetch_quote(self) -> bool:
        params = {"symbol": self.cfg.td_symbol, "apikey": self.cfg.td_api_key}
        with self._lock:
            self._requests += 1
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(TD_QUOTE_URL, params=params)
            data = resp.json()
        except httpx.HTTPError as exc:
            self.set_error(f"Network error contacting Twelve Data: {exc}")
            return False
        except json.JSONDecodeError:
            self.set_error("Twelve Data returned a non-JSON response.")
            return False

        if not isinstance(data, dict):
            self.set_error("Unexpected response shape from Twelve Data.")
            return False
        if data.get("status") == "error" or ("code" in data and "message" in data and "close" not in data):
            code = data.get("code")
            message = str(data.get("message") or "unknown error")
            hint = ""
            if code == 429 or "limit" in message.lower() or "credit" in message.lower():
                hint = " Rate limit reached: lower the polling rate or wait for the daily credit reset."
            self.set_error(f"Twelve Data error {code}: {message}.{hint}")
            return False
        close = data.get("close")
        if close in (None, ""):
            self.set_error("Twelve Data response contained no 'close' price for this symbol.")
            return False
        try:
            price = float(close)
        except (TypeError, ValueError):
            self.set_error("Twelve Data returned a non-numeric price.")
            return False

        ts = _td_timestamp(data)
        prev_close = None
        try:
            if data.get("previous_close") not in (None, ""):
                prev_close = float(data["previous_close"])
        except (TypeError, ValueError):
            prev_close = None
        self.set_tick(
            Tick(
                price=price,
                ts=ts,
                received_at=datetime.now(UTC),
                source=self.name,
                transport=self.transport,
                prev_close=prev_close,
            )
        )
        return True

    # -- WebSocket ---------------------------------------------------------- #
    def _run_ws(self) -> None:
        if not self.cfg.td_api_key:
            self.set_error("No API key configured (TWELVEDATA_API_KEY).")
            return
        try:
            from websockets.sync.client import connect
        except Exception as exc:  # pragma: no cover
            self.set_error(f"websockets library unavailable: {exc}. Falling back is not automatic; set TWELVEDATA_TRANSPORT=poll.")
            return

        url = f"{TD_WS_URL}?apikey={self.cfg.td_api_key}"
        backoff = self.cfg.reconnect_backoff_seconds
        while not self._stop.is_set():
            try:
                with connect(url, open_timeout=15, close_timeout=5) as ws:
                    ws.send(json.dumps({
                        "action": "subscribe",
                        "params": {"symbols": self.cfg.td_symbol},
                    }))
                    self._connected = True
                    backoff = self.cfg.reconnect_backoff_seconds
                    while not self._stop.is_set():
                        try:
                            raw = ws.recv(timeout=60)
                        except TimeoutError:
                            continue
                        self._handle_ws_message(raw)
            except Exception as exc:
                self.set_error(f"WebSocket connection failed: {exc}")
                self._stop.wait(min(self.cfg.max_backoff_seconds, backoff))
                backoff = min(self.cfg.max_backoff_seconds, backoff * 2)

    def _handle_ws_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        event = msg.get("event")
        if event == "price":
            try:
                price = float(msg["price"])
            except (KeyError, TypeError, ValueError):
                return
            ts = datetime.fromtimestamp(int(msg.get("timestamp") or time.time()), tz=UTC)
            self.set_tick(
                Tick(price=price, ts=ts, received_at=datetime.now(UTC),
                     source=self.name, transport="websocket")
            )
        elif event == "subscribe-status":
            if msg.get("status") != "ok":
                self.set_error(f"Subscription rejected: {msg}")
        elif event == "error":
            self.set_error(f"Provider error {msg.get('code')}: {msg.get('message')}")


def _td_timestamp(data: dict[str, Any]) -> datetime:
    raw_ts = data.get("timestamp")
    if raw_ts not in (None, ""):
        try:
            return datetime.fromtimestamp(int(raw_ts), tz=UTC)
        except (TypeError, ValueError):
            pass
    raw_dt = data.get("datetime")
    if raw_dt:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                # Twelve Data returns exchange-local time; forex quotes are reported in UTC.
                return datetime.strptime(str(raw_dt), fmt).replace(tzinfo=UTC)
            except ValueError:
                continue
    return datetime.now(UTC)


# --------------------------------------------------------------------------- #
# Replay (testing only - clearly labelled)
# --------------------------------------------------------------------------- #
class ReplayFeed(BaseFeed):
    name = "CSV Replay (NOT LIVE)"
    transport = "replay"
    is_replay = True

    def __init__(self, path: str, speed: float, loop: bool, settlement_windows_only: bool = True) -> None:
        super().__init__()
        self.path = path
        self.speed = max(0.1, float(speed))
        self.loop = loop
        self._candles: list[Candle] = []
        self._meta: dict[str, Any] = {}
        self._virtual: datetime = datetime.now(UTC)
        self._ready = threading.Event()
        self._progress = 0
        self._settlement_windows_only = settlement_windows_only
        self._notes.append(
            "REPLAY MODE: prices are real historical candles played back at speed. "
            "They are not current market prices and trades here are not live results."
        )
        self._load()

    def _load(self) -> None:
        try:
            candles, meta = load_candles(self.path, "UTC")
        except Exception as exc:
            self.set_error(f"Could not load replay file: {exc}")
            return
        if self._settlement_windows_only:
            filtered = [c for c in candles if _in_settlement_window(c.dt)]
            if filtered:
                candles = filtered
                meta["warnings"].append(
                    "Replay limited to 09:20-10:40 Tokyo on settlement dates to keep playback quick."
                )
        self._candles = candles
        self._meta = meta
        if candles:
            with self._lock:
                self._virtual = candles[0].dt
            self._ready.set()
            self._notes.append(
                f"Replaying {meta['rows']} candles from {meta['file']} "
                f"({meta['interval_label']} bars, {meta['first']} to {meta['last']})."
            )

    def meta(self) -> dict[str, Any]:
        return dict(self._meta)

    def clock(self) -> datetime:
        with self._lock:
            return self._virtual

    def _run(self) -> None:
        if not self._candles:
            return
        while not self._stop.is_set():
            for i, candle in enumerate(self._candles):
                if self._stop.is_set():
                    return
                with self._lock:
                    previous = self._virtual
                    self._virtual = candle.dt
                    self._progress = i
                gap = (candle.dt - previous).total_seconds()
                sleep_for = min(1.0, max(0.0, gap / self.speed))
                self.set_tick(
                    Tick(
                        price=candle.close,
                        ts=candle.dt,
                        received_at=datetime.now(UTC),
                        source=self.name,
                        transport="replay",
                        bid=candle.bid,
                        ask=candle.ask,
                        synthetic=bool(self._meta.get("label")),
                    )
                )
                if sleep_for:
                    self._stop.wait(sleep_for)
            if not self.loop:
                return

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        payload = super().status(now)
        payload["replay_file"] = self._meta.get("file")
        payload["replay_label"] = self._meta.get("label")
        payload["replay_progress"] = self._progress
        payload["replay_total"] = len(self._candles)
        payload["replay_virtual_now"] = self.clock().isoformat()
        return payload


def _in_settlement_window(dt_utc: datetime) -> bool:
    tokyo = dt_utc.astimezone(cal.TOKYO)
    if not cal.is_settlement_date(tokyo.date()):
        return False
    minutes = tokyo.hour * 60 + tokyo.minute
    return 9 * 60 + 20 <= minutes <= 10 * 60 + 40


# --------------------------------------------------------------------------- #
# No feed
# --------------------------------------------------------------------------- #
class NullFeed(BaseFeed):
    name = "None configured"
    transport = "none"

    def __init__(self, reason: str = "No market data provider is configured.") -> None:
        super().__init__()
        self._notes.append(reason)
        self.set_error(reason)

    def _run(self) -> None:
        return


# --------------------------------------------------------------------------- #
# Service wrapper
# --------------------------------------------------------------------------- #
class MarketService:
    """Owns the active feed and answers 'is the price usable right now'."""

    def __init__(self, cfg: EnvConfig) -> None:
        self.cfg = cfg
        self._lock = threading.RLock()
        self.feed: BaseFeed = self._build_feed(cfg)

    def _hot_window(self) -> bool:
        tokyo = cal.tokyo_now()
        if not cal.is_settlement_date(tokyo.date()):
            return False
        minutes = tokyo.hour * 60 + tokyo.minute
        return 9 * 60 + 20 <= minutes <= 10 * 60 + 40

    def _build_feed(self, cfg: EnvConfig) -> BaseFeed:
        if cfg.data_source == "replay":
            if not cfg.replay_file:
                return NullFeed("DATA_SOURCE=replay but REPLAY_FILE is not set.")
            path = Path(cfg.replay_file)
            if not path.is_absolute():
                path = (Path.cwd() / path)
            if not path.exists():
                return NullFeed(f"Replay file not found: {cfg.replay_file}")
            return ReplayFeed(str(path), cfg.replay_speed, cfg.replay_loop,
                              settlement_windows_only=not _truthy("REPLAY_FULL_DAY"))
        if cfg.data_source == "none":
            return NullFeed("DATA_SOURCE=none. Set DATA_SOURCE=twelvedata with an API key to see prices.")
        return TwelveDataFeed(cfg, self._hot_window)

    def start(self) -> None:
        self.feed.start()

    def stop(self) -> None:
        self.feed.stop()

    def restart(self) -> None:
        self.feed.restart()

    def clock(self) -> datetime:
        return self.feed.clock()

    def tick(self) -> Tick | None:
        return self.feed.current()

    def price_for_trade(self) -> tuple[float | None, datetime | None, str]:
        """Return (price, provider_ts, reason_if_unusable). Never invents a price."""
        tick = self.feed.current()
        if tick is None:
            status = self.feed.status()
            return None, None, status.get("error") or "No price has been received yet."
        if self.feed.is_replay:
            return tick.price, tick.ts, ""
        age = tick.age_seconds()
        if age > self.cfg.stale_after_seconds:
            return None, tick.ts, (
                f"Last price is {int(age)}s old (limit {self.cfg.stale_after_seconds}s); "
                "treated as unavailable rather than reused as a fresh price."
            )
        return tick.price, tick.ts, ""

    def snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        status = self.feed.status(now)
        tick = self.feed.current()
        if self.feed.is_replay:
            state = "REPLAY"
            detail = "Historical candles replayed at speed - not live market data."
        elif tick is None:
            state = "UNAVAILABLE"
            detail = status.get("error") or "Waiting for the first price from the provider."
        else:
            age = tick.age_seconds(now)
            if age > self.cfg.stale_after_seconds:
                state = "STALE"
                detail = f"Last quote is {int(age)}s old."
            elif not status["connected"]:
                state = "STALE"
                detail = "Provider connection lost; showing the last received quote."
            else:
                state = "LIVE"
                detail = "Quote timestamp shown below; the provider does not declare a delay for this symbol."
        age = tick.age_seconds(now) if tick else None
        change = None
        change_pct = None
        if tick and tick.prev_close:
            change = tick.price - tick.prev_close
            change_pct = change / tick.prev_close * 100.0
        return {
            "status": state,
            "detail": detail,
            "feed": status,
            "price": tick.price if tick else None,
            "price_ts": tick.ts.isoformat() if tick else None,
            "age_seconds": age,
            "prev_close": tick.prev_close if tick else None,
            "change": change,
            "change_pct": change_pct,
            "has_bid_ask": bool(tick and tick.bid is not None and tick.ask is not None),
            "is_replay": self.feed.is_replay,
            "data_source": self.cfg.data_source,
        }


def _truthy(name: str) -> bool:
    import os
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")
