"""Download real USD/JPY candles from Twelve Data (feature 7).

Shared by the CLI (`scripts/fetch_history.py`) and the dashboard's "Get real
history" button. Nothing is synthesised: if the provider returns an error the
message is passed through unchanged, and only rows the provider actually sent
are written.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import httpx

from .config import DATA_DIR

URL = "https://api.twelvedata.com/time_series"
HISTORY_DIR = DATA_DIR / "history"


class ProviderError(RuntimeError):
    """Raised with the provider's own message when the API refuses a request."""


def fetch_window(client: httpx.Client, key: str, symbol: str, interval: str,
                 start: datetime, end: datetime) -> list[dict]:
    params = {
        "symbol": symbol,
        "interval": interval,
        "start_date": start.strftime("%Y-%m-%d %H:%M:%S"),
        "end_date": end.strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": "UTC",
        "order": "ASC",
        "outputsize": 5000,
        "apikey": key,
    }
    resp = client.get(URL, params=params, timeout=60)
    try:
        data = resp.json()
    except Exception:
        raise ProviderError(f"Provider returned non-JSON (HTTP {resp.status_code}): {resp.text[:400]}")
    if isinstance(data, dict) and data.get("status") == "error":
        raise ProviderError(f"Twelve Data error {data.get('code')}: {data.get('message')}")
    return (data or {}).get("values") or []


def download(key: str, symbol: str = "USD/JPY", interval: str = "5min",
             start: str = "2024-01-01", end: str = "2024-03-31",
             window_days: int = 14, sleep_seconds: float = 8.0,
             progress: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Fetch the range in windows and return CSV rows plus counts."""
    if not key:
        raise ProviderError("No Twelve Data API key configured (TWELVEDATA_API_KEY).")
    start_dt = datetime.strptime(start, "%Y-%m-%d")
    end_dt = datetime.strptime(end, "%Y-%m-%d")
    if end_dt <= start_dt:
        raise ValueError("end must be after start")
    if (end_dt - start_dt).days > 366:
        raise ValueError("range is limited to one year per request")

    rows: list[str] = []
    windows = 0
    cursor = start_dt
    with httpx.Client() as client:
        while cursor < end_dt:
            window_end = min(cursor + timedelta(days=window_days), end_dt)
            windows += 1
            if progress:
                progress({"message": f"requesting {cursor:%Y-%m-%d} to {window_end:%Y-%m-%d}",
                          "bars": len(rows), "windows": windows})
            values = fetch_window(client, key, symbol, interval, cursor, window_end)
            for v in values:
                try:
                    rows.append(
                        f"{v['datetime']},{float(v['open']):.3f},{float(v['high']):.3f},"
                        f"{float(v['low']):.3f},{float(v['close']):.3f}"
                    )
                except (KeyError, TypeError, ValueError):
                    continue
            cursor = window_end + timedelta(seconds=1)
            if cursor < end_dt and sleep_seconds > 0:
                time.sleep(sleep_seconds)
    if not rows:
        raise ProviderError("The provider returned no bars for this range - nothing was written.")
    return {"rows": rows, "bars": len(rows), "windows": windows,
            "symbol": symbol, "interval": interval, "start": start, "end": end}


def write_csv(path: Path, result: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = [
        f"# label: REAL {result['symbol']} {result['interval']} data from Twelve Data "
        f"({result['start']} to {result['end']}, UTC)",
        "datetime,open,high,low,close",
    ]
    path.write_text("\n".join(header + result["rows"]) + "\n", encoding="utf-8")
    return path


def default_filename(symbol: str, interval: str, start: str, end: str) -> str:
    safe = symbol.replace("/", "")
    return f"{safe}_{interval}_{start}_to_{end}.csv"


def list_history_files() -> list[dict[str, Any]]:
    """Downloaded CSVs in data/history with their label line."""
    out: list[dict[str, Any]] = []
    if not HISTORY_DIR.exists():
        return out
    for path in sorted(HISTORY_DIR.glob("*.csv")):
        label = ""
        try:
            with path.open(encoding="utf-8") as fh:
                for _ in range(5):
                    line = fh.readline()
                    if line.startswith("# label:"):
                        label = line.split(":", 1)[1].strip()
                        break
        except OSError:
            pass
        out.append({"name": path.name, "size": path.stat().st_size, "label": label})
    return out
