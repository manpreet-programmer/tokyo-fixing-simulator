#!/usr/bin/env python3
"""Download real 5-minute USD/JPY candles from Twelve Data into the CSV format
the backtester expects.

    export TWELVEDATA_API_KEY=your_key
    python scripts/fetch_history.py --start 2024-01-01 --end 2024-03-31

The download logic lives in app/history_download.py and is shared with the
dashboard's "Get real history" button. Nothing is synthesised: if the provider
returns an error, the script stops and prints the provider's own message.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.history_download import (HISTORY_DIR, ProviderError, default_filename,  # noqa: E402
                                  download, write_csv)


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

    try:
        result = download(key, symbol=args.symbol, interval=args.interval, start=args.start,
                          end=args.end, window_days=args.window_days, sleep_seconds=args.sleep,
                          progress=lambda p: print(f"{p['message']}  (bars so far: {p['bars']})"))
    except ProviderError as exc:
        print(f"Provider error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Invalid request: {exc}", file=sys.stderr)
        return 2

    name = args.out or default_filename(args.symbol, args.interval, args.start, args.end)
    out = write_csv(HISTORY_DIR / name, result)
    print(f"\nwrote {result['bars']} real bars to {out}")
    print("Import it in the dashboard's Backtest tab (timezone: UTC).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
