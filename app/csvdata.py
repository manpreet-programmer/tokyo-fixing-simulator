"""CSV candle loading shared by the replay feed and the backtester.

Accepted shapes (column names are matched case-insensitively):

    datetime,open,high,low,close
    date,time,open,high,low,close
    timestamp,open,high,low,close
    datetime,open,high,low,close,bid,ask        (optional bid/ask columns)

Lines beginning with '#' are comments. A comment of the form
``# label: <text>`` is carried through as the dataset label so imported data
can be marked, for example, as SYNTHETIC test data.
"""
from __future__ import annotations

import csv
import io
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

UTC = timezone.utc
TOKYO = ZoneInfo("Asia/Tokyo")

_TIME_KEYS = ("datetime", "date_time", "timestamp", "time_utc", "utc", "time", "date")
_OHLC = ("open", "high", "low", "close")


@dataclass
class Candle:
    dt: datetime          # UTC, aware
    open: float
    high: float
    low: float
    close: float
    bid: float | None = None
    ask: float | None = None

    @property
    def tokyo_dt(self) -> datetime:
        return self.dt.astimezone(TOKYO)


def _parse_dt(text: str, default_tz: ZoneInfo) -> datetime | None:
    text = (text or "").strip()
    if not text:
        return None
    candidate = text.replace("Z", "+00:00")
    if candidate.isdigit() and len(candidate) >= 10:
        # unix seconds (or milliseconds)
        value = int(candidate)
        if value > 10_000_000_000:
            value //= 1000
        return datetime.fromtimestamp(value, tz=UTC)
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S",
                "%Y/%m/%d %H:%M", "%d/%m/%Y %H:%M", "%m/%d/%Y %H:%M", "%Y-%m-%d"):
        try:
            parsed = datetime.fromisoformat(candidate) if fmt is None else datetime.strptime(candidate, fmt)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=default_tz)
        return parsed.astimezone(UTC)
    return None


def _to_float(text: str | None) -> float | None:
    if text is None:
        return None
    text = text.strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def load_candles(source: str | Path | io.IOBase, default_tz_name: str = "UTC") -> tuple[list[Candle], dict[str, Any]]:
    """Parse a CSV file (path or file-like) into UTC candles plus metadata."""
    try:
        tz = ZoneInfo(default_tz_name)
    except Exception:
        tz = UTC
        default_tz_name = "UTC"

    if isinstance(source, (str, Path)):
        text = Path(source).read_text(encoding="utf-8-sig", errors="replace")
        name = Path(source).name
    else:
        raw = source.read()
        text = raw.decode("utf-8-sig", errors="replace") if isinstance(raw, bytes) else raw
        name = getattr(source, "name", "upload.csv")

    label = ""
    body_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            low = stripped.lstrip("#").strip()
            if low.lower().startswith("label:"):
                label = low.split(":", 1)[1].strip()
            continue
        if not stripped:
            continue
        body_lines.append(line)
    if not body_lines:
        raise ValueError("The CSV file has no data rows.")

    sample = "\n".join(body_lines[:5])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO("\n".join(body_lines)), dialect)
    header = [h.strip().lower() for h in next(reader)]
    index = {h: i for i, h in enumerate(header)}

    has_sep_date_time = "date" in index and "time" in index and "datetime" not in index
    time_key = None
    if not has_sep_date_time:
        for key in _TIME_KEYS:
            if key in index:
                time_key = key
                break
    if time_key is None and not has_sep_date_time:
        raise ValueError(
            "No datetime column found. Expected one of: datetime, date_time, timestamp, time, date."
        )
    missing = [k for k in _OHLC if k not in index]
    if missing:
        raise ValueError(f"Missing OHLC column(s): {', '.join(missing)}")

    candles: list[Candle] = []
    skipped = 0
    for row in reader:
        if not row or not any(cell.strip() for cell in row):
            continue
        try:
            if has_sep_date_time:
                raw_time = f"{row[index['date']].strip()} {row[index['time']].strip()}"
            else:
                raw_time = row[index[time_key]]
            dt = _parse_dt(raw_time, tz)
            o = _to_float(row[index["open"]])
            h = _to_float(row[index["high"]])
            l = _to_float(row[index["low"]])
            c = _to_float(row[index["close"]])
        except (IndexError, KeyError):
            skipped += 1
            continue
        if dt is None or None in (o, h, l, c):
            skipped += 1
            continue
        bid = _to_float(row[index["bid"]]) if "bid" in index else None
        ask = _to_float(row[index["ask"]]) if "ask" in index else None
        candles.append(Candle(dt=dt, open=o, high=h, low=l, close=c, bid=bid, ask=ask))

    if not candles:
        raise ValueError("No usable rows: every row was missing a valid timestamp or price.")

    candles.sort(key=lambda c: c.dt)
    deltas = [
        (candles[i + 1].dt - candles[i].dt).total_seconds()
        for i in range(min(len(candles) - 1, 500))
        if candles[i + 1].dt > candles[i].dt
    ]
    interval = statistics.median(deltas) if deltas else 0.0

    meta = {
        "file": name,
        "label": label,
        "rows": len(candles),
        "skipped_rows": skipped,
        "columns": header,
        "has_bid_ask": "bid" in index and "ask" in index,
        "default_tz": default_tz_name,
        "first": candles[0].dt.isoformat(),
        "last": candles[-1].dt.isoformat(),
        "interval_seconds": interval,
        "interval_label": _interval_label(interval),
        "warnings": [],
    }
    if interval > 300:
        meta["warnings"].append(
            f"Median spacing is {meta['interval_label']}; the strategy needs 5-minute or finer data "
            "to place entries and exits at 09:30 / 09:55 / 10:30 Tokyo."
        )
    if "bid" not in index or "ask" not in index:
        meta["warnings"].append(
            "No bid/ask columns: midpoint prices with the configured spread assumption were used."
        )
    return candles, meta


def _interval_label(seconds: float) -> str:
    if seconds <= 0:
        return "unknown"
    if seconds % 3600 == 0:
        return f"{int(seconds // 3600)}h"
    if seconds % 60 == 0:
        return f"{int(seconds // 60)}m"
    return f"{int(seconds)}s"


def iter_rows_as_ticks(candles: Iterable[Candle]):
    """Replay yields the candle close as the traded price at that candle's timestamp."""
    for candle in candles:
        yield candle.dt, candle.close, candle.bid, candle.ask
