"""Market data feeds: Twelve Data (REST default, optional WS), Replay CSV, or None.

Never invents a price. Always reports the provider's own timestamp, age, and error text.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Callable

import httpx

from app.calendar_utils import get_settlement_info, load_holidays
from app.config import (
    AppConfig,
    JST,
    PAIR,
    RECORD_END_HM,
    RECORD_START_HM,
    ROOT_DIR,
    UTC,
)
from app.csvdata import Candle, Dataset, load_csv_file

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Quote:
    price: float | None
    ts: datetime | None  # Provider's quote timestamp (UTC)
    source: str  # "twelvedata" | "replay" | "none"
    provider_label: str
    is_synthetic: bool = False
    error: str | None = None
    received_at: datetime | None = None

    def to_status_dict(self, now_utc: datetime, stale_threshold_s: int) -> dict:
        if self.price is None or self.ts is None:
            return {
                "badge": "UNAVAILABLE",
                "trust": "blocked",
                "price": None,
                "pair": PAIR,
                "ts_utc": None,
                "age_s": None,
                "source": self.source,
                "provider_label": self.provider_label,
                "is_synthetic": self.is_synthetic,
                "error": self.error,
                "stale_threshold_s": stale_threshold_s,
            }
        age_s = max(0.0, (now_utc - self.ts).total_seconds())
        is_stale = age_s > stale_threshold_s
        if self.is_synthetic:
            trust = "provisional"
        elif is_stale:
            trust = "blocked"
        else:
            trust = "validated"
        return {
            "badge": "STALE" if is_stale else "LIVE",
            "trust": trust,
            "price": self.price,
            "pair": PAIR,
            "ts_utc": self.ts.isoformat(),
            "age_s": round(age_s, 1),
            "source": self.source,
            "provider_label": self.provider_label,
            "is_synthetic": self.is_synthetic,
            "error": self.error,
            "stale_threshold_s": stale_threshold_s,
        }


def _parse_td_timestamp(data: dict) -> datetime | None:
    """Extract provider timestamp from Twelve Data JSON without fabricating one."""
    raw_ts = data.get("timestamp")
    if raw_ts is not None:
        try:
            return datetime.fromtimestamp(float(raw_ts), tz=UTC)
        except (ValueError, TypeError, OSError):
            pass
    raw_dt = data.get("datetime")
    if isinstance(raw_dt, str) and raw_dt.strip():
        try:
            dt = datetime.fromisoformat(raw_dt.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC)
        except ValueError:
            pass
    return None


class MarketFeed:
    """Base market feed providing latest Quote and current simulated/real UTC clock."""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.latest_quote = Quote(
            price=None,
            ts=None,
            source=cfg.data_source,
            provider_label="None",
            error=None,
        )
        self._stop_event: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self._on_quote: Callable[[Quote], None] | None = None

    def current_time(self) -> datetime:
        return datetime.now(UTC)

    def get_quote(self) -> Quote:
        return self.latest_quote

    async def start(self, on_quote: Callable[[Quote], None] | None = None) -> None:
        self._on_quote = on_quote
        self._stop_event = asyncio.Event()

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


class NoneFeed(MarketFeed):
    """Feed used when DATA_SOURCE=none or API key is missing."""

    def __init__(self, cfg: AppConfig, reason: str) -> None:
        super().__init__(cfg)
        self.latest_quote = Quote(
            price=None,
            ts=None,
            source="none",
            provider_label="No live feed configured",
            is_synthetic=False,
            error=reason,
        )


class TwelveDataFeed(MarketFeed):
    """Twelve Data USD/JPY feed (REST polling default, optional WebSocket)."""

    REST_URL = "https://api.twelvedata.com/quote"
    WS_URL = "wss://ws.twelvedata.com/v1/quotes/price"

    def __init__(self, cfg: AppConfig) -> None:
        super().__init__(cfg)
        self._label = f"Twelve Data ({'WebSocket' if cfg.twelvedata_transport == 'ws' else 'REST'})"
        if not cfg.twelvedata_api_key:
            self.latest_quote = Quote(
                price=None,
                ts=None,
                source="twelvedata",
                provider_label=self._label,
                error="Market data unavailable — add TWELVEDATA_API_KEY to .env and restart.",
            )
        else:
            self.latest_quote = Quote(
                price=None,
                ts=None,
                source="twelvedata",
                provider_label=self._label,
                error="Waiting for first quote from Twelve Data.",
            )

    def _poll_interval(self) -> int:
        now_jst = datetime.now(JST)
        holidays = load_holidays(self.cfg.holidays_path)
        info = get_settlement_info(now_jst.date(), holidays=holidays)
        if info and not info.is_holiday:
            start = time(RECORD_START_HM[0], RECORD_START_HM[1], 0)
            end = time(RECORD_END_HM[0], RECORD_END_HM[1], 0)
            if start <= now_jst.time() <= end:
                return self.cfg.poll_interval_active_s
        return self.cfg.poll_interval_idle_s

    async def start(self, on_quote: Callable[[Quote], None] | None = None) -> None:
        await super().start(on_quote)
        if not self.cfg.twelvedata_api_key:
            return
        if self.cfg.twelvedata_transport == "ws":
            self._task = asyncio.create_task(self._run_ws())
        else:
            self._task = asyncio.create_task(self._run_rest())

    async def _fetch_once(self, client: httpx.AsyncClient) -> Quote:
        now_utc = datetime.now(UTC)
        try:
            resp = await client.get(
                self.REST_URL,
                params={"symbol": PAIR, "apikey": self.cfg.twelvedata_api_key},
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            return Quote(
                price=self.latest_quote.price,
                ts=self.latest_quote.ts,
                source="twelvedata",
                provider_label=self._label,
                error=f"Twelve Data network error: {exc}",
                received_at=now_utc,
            )

        if resp.status_code != 200:
            err_text = resp.text.strip()[:240]
            try:
                body = resp.json()
                if isinstance(body, dict) and body.get("message"):
                    err_text = body["message"]
            except ValueError:
                pass
            return Quote(
                price=self.latest_quote.price,
                ts=self.latest_quote.ts,
                source="twelvedata",
                provider_label=self._label,
                error=f"Twelve Data error {resp.status_code}: {err_text}",
                received_at=now_utc,
            )

        try:
            data = resp.json()
        except ValueError:
            return Quote(
                price=self.latest_quote.price,
                ts=self.latest_quote.ts,
                source="twelvedata",
                provider_label=self._label,
                error="Twelve Data returned unreadable JSON.",
                received_at=now_utc,
            )

        if isinstance(data, dict) and data.get("status") == "error":
            code = data.get("code", "error")
            msg = data.get("message", "Unknown provider error")
            return Quote(
                price=self.latest_quote.price,
                ts=self.latest_quote.ts,
                source="twelvedata",
                provider_label=self._label,
                error=f"Twelve Data error {code}: {msg}",
                received_at=now_utc,
            )

        raw_price = data.get("close") or data.get("price") or data.get("rate")
        ts = _parse_td_timestamp(data)
        try:
            price = float(raw_price) if raw_price is not None else None
        except (ValueError, TypeError):
            price = None

        if price is None or price <= 0 or ts is None:
            return Quote(
                price=self.latest_quote.price,
                ts=self.latest_quote.ts,
                source="twelvedata",
                provider_label=self._label,
                error="Twelve Data response lacked a valid price or timestamp.",
                received_at=now_utc,
            )

        return Quote(
            price=price,
            ts=ts,
            source="twelvedata",
            provider_label=self._label,
            is_synthetic=False,
            error=None,
            received_at=now_utc,
        )

    async def _run_rest(self) -> None:
        assert self._stop_event is not None
        async with httpx.AsyncClient() as client:
            while not self._stop_event.is_set():
                q = await self._fetch_once(client)
                self.latest_quote = q
                if self._on_quote:
                    self._on_quote(q)
                interval = self._poll_interval()
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    continue

    async def _run_ws(self) -> None:
        import websockets

        assert self._stop_event is not None
        url = f"{self.WS_URL}?apikey={self.cfg.twelvedata_api_key}"
        while not self._stop_event.is_set():
            try:
                async with websockets.connect(url, ping_interval=20) as ws:
                    await ws.send(
                        json.dumps({"action": "subscribe", "params": {"symbols": PAIR}})
                    )
                    async for raw in ws:
                        if self._stop_event.is_set():
                            break
                        now_utc = datetime.now(UTC)
                        try:
                            msg = json.loads(raw)
                        except ValueError:
                            continue
                        if msg.get("event") == "price":
                            price_val = msg.get("price")
                            ts = _parse_td_timestamp(msg)
                            try:
                                price = float(price_val) if price_val is not None else None
                            except (ValueError, TypeError):
                                price = None
                            if price and price > 0 and ts is not None:
                                q = Quote(
                                    price=price,
                                    ts=ts,
                                    source="twelvedata",
                                    provider_label=self._label,
                                    is_synthetic=False,
                                    error=None,
                                    received_at=now_utc,
                                )
                                self.latest_quote = q
                                if self._on_quote:
                                    self._on_quote(q)
                        elif msg.get("status") == "error":
                            err = f"Twelve Data error {msg.get('code', 'ws')}: {msg.get('message', 'WebSocket error')}"
                            self.latest_quote = Quote(
                                price=self.latest_quote.price,
                                ts=self.latest_quote.ts,
                                source="twelvedata",
                                provider_label=self._label,
                                error=err,
                                received_at=now_utc,
                            )
            except Exception as exc:
                self.latest_quote = Quote(
                    price=self.latest_quote.price,
                    ts=self.latest_quote.ts,
                    source="twelvedata",
                    provider_label=self._label,
                    error=f"Twelve Data WebSocket disconnected: {exc}",
                    received_at=datetime.now(UTC),
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=10.0)
                except asyncio.TimeoutError:
                    continue


class ReplayFeed(MarketFeed):
    """Plays back a 5-minute CSV at configurable speed for offline live-path testing."""

    def __init__(self, cfg: AppConfig) -> None:
        super().__init__(cfg)
        self._path = Path(cfg.replay_file)
        if not self._path.is_absolute():
            self._path = ROOT_DIR / self._path
        self._dataset: Dataset | None = None
        self._stream: list[Candle] = []
        self._idx = 0
        self._sim_now: datetime = datetime.now(UTC)
        self._wall_start: datetime = datetime.now(UTC)
        self._sim_start: datetime = datetime.now(UTC)
        self._speed = max(1.0, float(cfg.replay_speed))

        if not self._path.exists():
            self.latest_quote = Quote(
                price=None,
                ts=None,
                source="replay",
                provider_label=f"REPLAY ({self._path.name})",
                is_synthetic=True,
                error=f"Replay CSV not found: {self._path}. Set REPLAY_FILE in .env and restart.",
            )
            return

        ds = load_csv_file(self._path, input_tz_name="UTC")
        self._dataset = ds
        holidays = load_holidays(cfg.holidays_path)
        start_iso = cfg.replay_start_date
        chosen_date = None
        if start_iso:
            try:
                from datetime import date

                chosen_date = date.fromisoformat(start_iso)
            except ValueError:
                chosen_date = None

        if chosen_date is None:
            # Start at the first settlement date present in the CSV
            for d in sorted(ds.by_date.keys()):
                info = get_settlement_info(d, holidays=holidays)
                if info and not info.is_holiday and (9, 30) in ds.by_date_hm.get(d, {}):
                    chosen_date = d
                    break

        if chosen_date is not None:
            # Start 5 minutes before 09:30 JST on chosen date
            start_utc = datetime.combine(chosen_date, time(9, 25), tzinfo=JST).astimezone(UTC)
            self._stream = [c for c in ds.candles if c.ts_utc >= start_utc - timedelta(minutes=5)]
            self._sim_start = start_utc
        else:
            self._stream = list(ds.candles)
            self._sim_start = self._stream[0].ts_utc

        self._sim_now = self._sim_start
        self._wall_start = datetime.now(UTC)
        self.latest_quote = Quote(
            price=None,
            ts=None,
            source="replay",
            provider_label=f"REPLAY · {ds.label}",
            is_synthetic=True,
            error=None,
        )

    def current_time(self) -> datetime:
        if not self._stream:
            return self._sim_now
        elapsed_real = (datetime.now(UTC) - self._wall_start).total_seconds()
        sim_dt = self._sim_start + timedelta(seconds=elapsed_real * self._speed)
        end_cap = self._stream[-1].ts_utc + timedelta(minutes=5)
        self._sim_now = min(sim_dt, end_cap)
        return self._sim_now

    def get_quote(self) -> Quote:
        if not self._stream or not self._dataset:
            return self.latest_quote
        now = self.current_time()
        while self._idx < len(self._stream) and self._stream[self._idx].ts_utc <= now:
            c = self._stream[self._idx]
            self.latest_quote = Quote(
                price=c.open,
                ts=c.ts_utc,
                source="replay",
                provider_label=f"REPLAY · {self._dataset.label}",
                is_synthetic=True,
                error=None,
                received_at=now,
            )
            self._idx += 1
        return self.latest_quote

    async def start(self, on_quote: Callable[[Quote], None] | None = None) -> None:
        await super().start(on_quote)
        self._wall_start = datetime.now(UTC)


def create_feed(cfg: AppConfig) -> MarketFeed:
    if cfg.data_source == "replay":
        return ReplayFeed(cfg)
    if cfg.data_source == "twelvedata":
        if not cfg.twelvedata_api_key:
            return TwelveDataFeed(cfg)
        return TwelveDataFeed(cfg)
    return NoneFeed(
        cfg,
        reason="Market data unavailable — set DATA_SOURCE=twelvedata and add TWELVEDATA_API_KEY to .env, then restart.",
    )
