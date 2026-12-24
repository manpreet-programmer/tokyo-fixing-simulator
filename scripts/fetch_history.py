#!/usr/bin/env python3
"""Download real 5-minute USD/JPY candles from Twelve Data into the CSV format
the backtester expects.

    export TWELVEDATA_API_KEY=your_key
    python scripts/fetch_history.py --start 2024-01-01 --end 2024-03-31

Notes
-----
* What history depth your plan allows is decided by Twelve Data, not by this
  script. If the provider returns fewer bars than requested, that is a plan
  limit; the script reports exactly what came back and writes only real rows.
* Requests are split into windows to stay inside the per-request row cap and
  to respect the free plan's per-minute credit limit.
* Nothing is synthesised: if the provider returns an error, the script stops
  and prints the provider's own message.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "history"
URL = "https://api.twelvedata.com/time_series"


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
        raise SystemExit(f"Provider returned non-JSON (HTTP {resp.status_code}): {resp.text[:400]}")
    if isinstance(data, dict) and data.get("status") == "error":
        raise SystemExit(
            f"Twelve Data error {data.get('code')}: {data.get('message')}\n"
            "This is a provider/plan response, not a bug in the script."
        )
    values = (data or {}).get("values") or []
    return values


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2024-01-01")
    ap.add_argument("--end", default="2024-03-31")
    ap.add_argument("--symbol", default="USD/JPY")
    ap.add_argument("--interval", default="5min")
    ap.add_argument("--window-days", type=int, default=14)
    ap.add_argument("--sleep", type=float, default=8.0,
                    help="seconds between requests (free plan: 8 credits/minute)")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    key = (os.environ.get("TWELVEDATA_API_KEY") or "").strip()
    if not key:
        print("Set TWELVEDATA_API_KEY first (see README.md).", file=sys.stderr)
        return 2

    start = datetime.strptime(args.start, "%Y-%m-%d")
    end = datetime.strptime(args.end, "%Y-%m-%d")
    rows: list[str] = []
    cursor = start
    with httpx.Client() as client:
        while cursor < end:
            window_end = min(cursor + timedelta(days=args.window_days), end)
            print(f"requesting {cursor:%Y-%m-%d} .. {window_end:%Y-%m-%d}")
            values = fetch_window(client, key, args.symbol, args.interval, cursor, window_end)
            for v in values:
                try:
                    rows.append(
                        f"{v['datetime']},{float(v['open']):.3f},{float(v['high']):.3f},"
                        f"{float(v['low']):.3f},{float(v['close']):.3f}"
                    )
                except (KeyError, TypeError, ValueError):
                    continue
            print(f"  received {len(values)} bars")
            cursor = window_end + timedelta(seconds=1)
            time.sleep(args.sleep)

    if not rows:
        print("No rows received - nothing written.", file=sys.stderr)
        return 1

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    name = args.out or f"usdjpy_{args.interval}_{args.start}_to_{args.end}.csv".replace(":", "-")
    out = OUT_DIR / name
    header = [
        f"# label: REAL {args.symbol} {args.interval} data from Twelve Data "
        f"({args.start} to {args.end}, UTC)",
        "datetime,open,high,low,close",
    ]
    out.write_text("\n".join(header + rows) + "\n", encoding="utf-8")
    print(f"\nwrote {len(rows)} real bars to {out}")
    print("Import it in the dashboard's Backtest tab (timezone: UTC).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
