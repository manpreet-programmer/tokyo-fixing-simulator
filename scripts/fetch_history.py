"""CLI wrapper to download real USD/JPY 5-minute history from Twelve Data."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import load_config
from app.history_download import fetch_twelvedata_history


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download real USD/JPY 5-minute candles from Twelve Data."
    )
    parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="Approximate number of trailing days to fetch (default: 30).",
    )
    parser.add_argument(
        "--out",
        type=str,
        default="",
        help="Optional output CSV path (default: data/history/usdjpy_5m_twelvedata.csv).",
    )
    args = parser.parse_args()

    cfg = load_config()
    if not cfg.twelvedata_api_key:
        print(
            "Error: TWELVEDATA_API_KEY is missing. Add it to .env and re-run.",
            file=sys.stderr,
        )
        sys.exit(1)

    out_path = Path(args.out) if args.out else None
    result = fetch_twelvedata_history(
        api_key=cfg.twelvedata_api_key,
        days=args.days,
        output_path=out_path,
    )
    qs = result["quality_summary"]
    print(
        f"Saved {result['total_bars']} bars to {result['file_path']} "
        f"({result['date_range']['start']} → {result['date_range']['end']}). "
        f"Day quality: good={qs['good']}, ok={qs['ok']}, poor={qs['poor']}."
    )


if __name__ == "__main__":
    main()
