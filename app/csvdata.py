"""CSV loader and data quality checker for 5-minute USD/JPY candles."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import JST, UTC


@dataclass(frozen=True)
class Candle:
    ts_utc: datetime
    ts_jst: datetime
    tokyo_date: date
    open: float
    high: float
    low: float
    close: float
    bid: float | None = None
    ask: float | None = None

    @property
    def hm_jst(self) -> tuple[int, int]:
        return (self.ts_jst.hour, self.ts_jst.minute)

    def to_dict(self) -> dict:
        d = {
            "ts_utc": self.ts_utc.isoformat(),
            "ts_jst": self.ts_jst.isoformat(),
            "tokyo_date": self.tokyo_date.isoformat(),
            "hm_jst": f"{self.ts_jst.hour:02d}:{self.ts_jst.minute:02d}",
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
        }
        if self.bid is not None:
            d["bid"] = self.bid
        if self.ask is not None:
            d["ask"] = self.ask
        return d


@dataclass
class Dataset:
    label: str
    source_name: str
    input_tz: str
    is_synthetic: bool
    candles: list[Candle]
    skipped_rows: int
    duplicate_rows: int
    warnings: list[str]
    by_date: dict[date, list[Candle]]
    by_date_hm: dict[date, dict[tuple[int, int], Candle]]
    quality_by_date: dict[str, dict]

    @property
    def start_date(self) -> date | None:
        return self.candles[0].tokyo_date if self.candles else None

    @property
    def end_date(self) -> date | None:
        return self.candles[-1].tokyo_date if self.candles else None


_DT_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
)


def _parse_timestamp(raw: str, tz: ZoneInfo) -> datetime:
    s = raw.strip()
    if not s:
        raise ValueError("Empty timestamp")
    # Support trailing Z
    iso_candidate = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(UTC)
    except ValueError:
        pass
    for fmt in _DT_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=tz).astimezone(UTC)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized datetime format: {raw!r}")


def _opt_float(val: str | None) -> float | None:
    if val is None:
        return None
    s = val.strip()
    if not s:
        return None
    try:
        num = float(s)
    except ValueError:
        return None
    if not (num == num) or num <= 0:
        return None
    return num


def assess_day_quality(candles_for_day: list[Candle]) -> dict:
    """Rate one Tokyo day's 5-min candle quality: good / ok / poor with gap details."""
    present_hm = {(c.ts_jst.hour, c.ts_jst.minute) for c in candles_for_day}
    required = [(9, 30), (9, 55), (10, 30)]
    missing_required = [f"{h:02d}:{m:02d}" for h, m in required if (h, m) not in present_hm]

    expected_window = []
    cur = datetime(2000, 1, 1, 9, 30)
    end = datetime(2000, 1, 1, 10, 30)
    while cur <= end:
        expected_window.append((cur.hour, cur.minute))
        cur += timedelta(minutes=5)
    missing_window = [
        f"{h:02d}:{m:02d}" for h, m in expected_window if (h, m) not in present_hm
    ]

    gaps_flagged: list[str] = []
    window_candles = sorted(
        [
            c
            for c in candles_for_day
            if time(9, 0) <= c.ts_jst.time() <= time(11, 0)
        ],
        key=lambda c: c.ts_utc,
    )
    for prev, nxt in zip(window_candles, window_candles[1:]):
        delta_min = (nxt.ts_utc - prev.ts_utc).total_seconds() / 60.0
        if delta_min > 5.1:
            gaps_flagged.append(
                f"{prev.ts_jst.strftime('%H:%M')}→{nxt.ts_jst.strftime('%H:%M')} ({int(round(delta_min))}m)"
            )

    if missing_required:
        badge = "poor"
        reason = f"Missing required candle(s): {', '.join(missing_required)} JST."
    elif len(missing_window) == 0 and not gaps_flagged:
        badge = "good"
        reason = "All 13 candles present across 09:30–10:30 JST with no gaps."
    elif len(missing_window) <= 3:
        badge = "ok"
        reason = f"Key candles present; {len(missing_window)} interior 5m candle(s) missing."
    else:
        badge = "poor"
        reason = f"{len(missing_window)} candles missing in 09:30–10:30 JST window."

    return {
        "badge": badge,
        "candle_count": len(candles_for_day),
        "window_present": len(expected_window) - len(missing_window),
        "window_expected": len(expected_window),
        "missing_required": missing_required,
        "missing_window": missing_window,
        "gaps": gaps_flagged,
        "reason": reason,
    }


def parse_csv_text(
    text: str,
    source_name: str = "uploaded.csv",
    input_tz_name: str = "UTC",
    explicit_label: str | None = None,
) -> Dataset:
    """Parse 5-minute OHLC CSV text into a normalized Dataset in UTC & Asia/Tokyo."""
    try:
        tz = ZoneInfo(input_tz_name)
    except Exception as exc:
        raise ValueError(
            f"Unknown timezone '{input_tz_name}'. Choose a valid IANA zone such as UTC, Asia/Tokyo, or Asia/Kolkata."
        ) from exc

    label = explicit_label or ""
    data_lines: list[str] = []
    for line in text.lstrip("\ufeff").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            comment_body = stripped[1:].strip()
            if comment_body.lower().startswith("label:") and not label:
                label = comment_body.split(":", 1)[1].strip()
            continue
        data_lines.append(line)

    if not data_lines:
        raise ValueError(
            "The CSV file is empty. Provide a header row with datetime, open, high, low, close."
        )

    reader = csv.DictReader(io.StringIO("\n".join(data_lines)))
    if not reader.fieldnames:
        raise ValueError("Could not read CSV header row.")

    col_map: dict[str, str] = {}
    for col in reader.fieldnames:
        if col is not None:
            col_map[col.strip().lower()] = col

    has_datetime = "datetime" in col_map or "timestamp" in col_map
    has_date_time = "date" in col_map and "time" in col_map
    if not has_datetime and not has_date_time:
        raise ValueError(
            "Missing timestamp column. Expected 'datetime' (or 'date' and 'time' columns)."
        )

    required_ohlc = ["open", "high", "low", "close"]
    missing_ohlc = [c for c in required_ohlc if c not in col_map]
    if missing_ohlc:
        raise ValueError(
            f"Missing required column(s): {', '.join(missing_ohlc)}. Required: datetime, open, high, low, close."
        )

    dt_col = col_map.get("datetime") or col_map.get("timestamp")
    date_col = col_map.get("date")
    time_col = col_map.get("time")
    bid_col = col_map.get("bid")
    ask_col = col_map.get("ask")

    by_ts: dict[datetime, Candle] = {}
    skipped_rows = 0
    duplicate_rows = 0
    warnings: list[str] = []

    for row in reader:
        try:
            if dt_col is not None:
                raw_ts = (row.get(dt_col) or "").strip()
            else:
                raw_ts = f"{(row.get(date_col) or '').strip()} {(row.get(time_col) or '').strip()}".strip()
            ts_utc = _parse_timestamp(raw_ts, tz)
            o = float((row.get(col_map["open"]) or "").strip())
            h = float((row.get(col_map["high"]) or "").strip())
            lo = float((row.get(col_map["low"]) or "").strip())
            c = float((row.get(col_map["close"]) or "").strip())
            if min(o, h, lo, c) <= 0:
                skipped_rows += 1
                continue
            bid = _opt_float(row.get(bid_col)) if bid_col else None
            ask = _opt_float(row.get(ask_col)) if ask_col else None
            ts_jst = ts_utc.astimezone(JST)
            candle = Candle(
                ts_utc=ts_utc,
                ts_jst=ts_jst,
                tokyo_date=ts_jst.date(),
                open=o,
                high=max(h, o, lo, c),
                low=min(lo, o, h, c),
                close=c,
                bid=bid,
                ask=ask,
            )
            if ts_utc in by_ts:
                duplicate_rows += 1
            by_ts[ts_utc] = candle
        except (ValueError, TypeError):
            skipped_rows += 1
            continue

    candles = sorted(by_ts.values(), key=lambda c: c.ts_utc)
    if not candles:
        raise ValueError(
            "No valid OHLC rows were found in the CSV. Check column names, timestamp format, and numeric prices."
        )

    if duplicate_rows:
        warnings.append(
            f"Deduplicated {duplicate_rows} row(s) with identical timestamps (kept latest)."
        )
    if skipped_rows:
        warnings.append(f"Skipped {skipped_rows} unreadable or invalid row(s).")

    by_date: dict[date, list[Candle]] = defaultdict(list)
    by_date_hm: dict[date, dict[tuple[int, int], Candle]] = defaultdict(dict)
    for candle in candles:
        by_date[candle.tokyo_date].append(candle)
        by_date_hm[candle.tokyo_date][candle.hm_jst] = candle

    quality_by_date = {
        d.isoformat(): assess_day_quality(day_candles)
        for d, day_candles in sorted(by_date.items())
    }

    if not label:
        label = Path(source_name).stem

    is_synthetic = (
        "synthetic" in label.lower() or "synthetic" in source_name.lower()
    )

    return Dataset(
        label=label,
        source_name=source_name,
        input_tz=input_tz_name,
        is_synthetic=is_synthetic,
        candles=candles,
        skipped_rows=skipped_rows,
        duplicate_rows=duplicate_rows,
        warnings=warnings,
        by_date=dict(by_date),
        by_date_hm=dict(by_date_hm),
        quality_by_date=quality_by_date,
    )


def load_csv_file(
    path: Path, input_tz_name: str = "UTC", explicit_label: str | None = None
) -> Dataset:
    if not path.exists():
        raise FileNotFoundError(f"CSV file not found: {path}")
    text = path.read_text(encoding="utf-8")
    return parse_csv_text(
        text=text,
        source_name=path.name,
        input_tz_name=input_tz_name,
        explicit_label=explicit_label,
    )
