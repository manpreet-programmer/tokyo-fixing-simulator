#!/usr/bin/env python3
"""Generate a SYNTHETIC 5-minute USD/JPY-shaped CSV for testing the engine.

This file is deliberately NOT real market data. It is a seeded random walk, so
it contains no Tokyo-fixing effect at all. Any backtest result produced from it
proves only that the software runs; it says nothing about the strategy.

    python scripts/make_synthetic_sample.py

Output: sample_data/SYNTHETIC_usdjpy_5m_sample.csv
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "sample_data" / "SYNTHETIC_usdjpy_5m_sample.csv"

START = datetime(2024, 1, 1, 0, 0)
END = datetime(2024, 3, 29, 0, 0)
STEP = timedelta(minutes=5)
SEED = 7


def main() -> int:
    rng = random.Random(SEED)
    price = 141.000
    rows: list[str] = []
    cursor = START
    while cursor < END:
        if cursor.weekday() >= 5:          # no weekend bars
            cursor += STEP
            continue
        drift = rng.gauss(0.0, 0.012)      # ~1.2 pips per 5-minute bar
        open_ = price
        close = max(1.0, open_ + drift)
        wick = abs(rng.gauss(0.0, 0.008))
        high = max(open_, close) + wick
        low = min(open_, close) - abs(rng.gauss(0.0, 0.008))
        rows.append(
            f"{cursor:%Y-%m-%d %H:%M:%S},{open_:.3f},{high:.3f},{low:.3f},{close:.3f}"
        )
        price = close
        cursor += STEP

    OUT.parent.mkdir(parents=True, exist_ok=True)
    header = [
        "# label: SYNTHETIC TEST DATA - seeded random walk, NOT real market prices",
        "# generated_by: scripts/make_synthetic_sample.py (seed=7, no Tokyo fixing effect)",
        "# purpose: lets the backtester and the replay feed be exercised offline",
        "datetime,open,high,low,close",
    ]
    OUT.write_text("\n".join(header + rows) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(rows)} bars, {OUT.stat().st_size/1024:.0f} KiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
