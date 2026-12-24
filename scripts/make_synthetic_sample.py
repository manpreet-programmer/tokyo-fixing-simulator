"""Generate a seeded random-walk SYNTHETIC USD/JPY 5-minute CSV sample.

Deliberately contains NO Tokyo-fixing drift or edge — it is for verifying the
pipeline, charts, blindfold audit, variants, and offline replay only.
"""

from __future__ import annotations

import csv
import random
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT_DIR / "sample_data" / "SYNTHETIC_usdjpy_5m_sample.csv"
JST = ZoneInfo("Asia/Tokyo")
UTC = ZoneInfo("UTC")


def generate_synthetic_csv(
    out_path: Path = OUT_PATH,
    start_date: date = date(2025, 1, 2),
    end_date: date = date(2025, 6, 30),
    seed: int = 20250955,
    start_price: float = 155.200,
) -> int:
    rng = random.Random(seed)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    price = start_price
    rows = 0

    with out_path.open("w", encoding="utf-8", newline="") as fh:
        fh.write(
            "# label: SYNTHETIC USD/JPY 5m sample (seeded random walk, no fixing effect)\n"
        )
        writer = csv.writer(fh)
        writer.writerow(["datetime", "open", "high", "low", "close"])

        cur_day = start_date
        while cur_day <= end_date:
            # Skip weekends
            if cur_day.weekday() < 5:
                # Emit 08:30–11:30 JST (37 five-minute bars covering pre/post fixing & full path)
                t = datetime.combine(cur_day, time(8, 30), tzinfo=JST)
                end_t = datetime.combine(cur_day, time(11, 30), tzinfo=JST)
                # Occasional small overnight drift
                price += rng.gauss(0.0, 0.14)
                price = max(120.0, min(185.0, price))
                while t <= end_t:
                    open_p = price
                    # Random walk step (zero mean, ~0.045 JPY std per 5m bar ≈ 4.5 pips)
                    step = rng.gauss(0.0, 0.045)
                    # Add a rare larger volatility burst so stops actually get exercised on a few days
                    if rng.random() < 0.004:
                        step += rng.choice([-1.0, 1.0]) * rng.uniform(0.65, 1.05)
                    close_p = max(120.0, min(185.0, open_p + step))
                    wick_up = abs(rng.gauss(0.0, 0.022))
                    wick_dn = abs(rng.gauss(0.0, 0.022))
                    high_p = max(open_p, close_p) + wick_up
                    low_p = min(open_p, close_p) - wick_dn

                    writer.writerow(
                        [
                            t.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
                            f"{open_p:.3f}",
                            f"{high_p:.3f}",
                            f"{low_p:.3f}",
                            f"{close_p:.3f}",
                        ]
                    )
                    rows += 1
                    price = close_p
                    t += timedelta(minutes=5)
            cur_day += timedelta(days=1)

    return rows


if __name__ == "__main__":
    count = generate_synthetic_csv()
    print(f"Wrote {count} synthetic 5m bars to {OUT_PATH}")
