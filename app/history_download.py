"""Download real USD/JPY 5-minute historical candles from Twelve Data with quality badges."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import httpx

from app.config import HISTORY_DIR, PAIR, UTC
from app.csvdata import load_csv_file

TD_SERIES_URL = "https://api.twelvedata.com/time_series"


def fetch_twelvedata_history(
    api_key: str,
    days: int = 30,
    output_path: Path | None = None,
) -> dict:
    """Fetch USD/JPY 5m bars from Twelve Data and write a labeled CSV."""
    key = api_key.strip()
    if not key:
        raise ValueError(
            "Market data unavailable — add TWELVEDATA_API_KEY to .env and restart to download real history."
        )

    days = max(1, min(365, int(days)))
    # ~288 five-minute FX bars per trading day
    target_bars = min(20_000, days * 288)
    collected: dict[str, dict] = {}
    end_date: str | None = None
    max_pages = max(1, (target_bars + 4999) // 5000)

    with httpx.Client(timeout=30.0) as client:
        for _ in range(max_pages):
            params: dict[str, str | int] = {
                "symbol": PAIR,
                "interval": "5min",
                "timezone": "UTC",
                "outputsize": 5000,
                "order": "ASC",
                "apikey": key,
            }
            if end_date:
                params["end_date"] = end_date
            try:
                resp = client.get(TD_SERIES_URL, params=params)
            except httpx.HTTPError as exc:
                raise RuntimeError(f"Twelve Data network error: {exc}") from exc

            if resp.status_code != 200:
                msg = resp.text.strip()[:240]
                try:
                    body = resp.json()
                    if isinstance(body, dict) and body.get("message"):
                        msg = body["message"]
                except ValueError:
                    pass
                raise RuntimeError(f"Twelve Data error {resp.status_code}: {msg}")

            data = resp.json()
            if isinstance(data, dict) and data.get("status") == "error":
                raise RuntimeError(
                    f"Twelve Data error {data.get('code', 'error')}: {data.get('message', 'Unknown error')}"
                )

            values = data.get("values") or []
            if not values:
                break

            for row in values:
                dt_str = row.get("datetime")
                if dt_str:
                    collected[dt_str] = row

            if len(values) < 5000 or len(collected) >= target_bars:
                break
            oldest = values[0].get("datetime")
            if not oldest or oldest == end_date:
                break
            end_date = oldest

    if not collected:
        raise RuntimeError(
            "Twelve Data returned no 5-minute USD/JPY bars for the requested range."
        )

    out_file = output_path or (HISTORY_DIR / "usdjpy_5m_twelvedata.csv")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with out_file.open("w", encoding="utf-8", newline="") as fh:
        fh.write(
            f"# label: Twelve Data USD/JPY 5m (real, fetched {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')})\n"
        )
        writer = csv.writer(fh)
        writer.writerow(["datetime", "open", "high", "low", "close"])
        for dt_key in sorted(collected.keys()):
            r = collected[dt_key]
            writer.writerow([dt_key, r["open"], r["high"], r["low"], r["close"]])

    dataset = load_csv_file(out_file, input_tz_name="UTC")
    quality_summary = {"good": 0, "ok": 0, "poor": 0}
    days_list = []
    for d_str, q in sorted(dataset.quality_by_date.items(), reverse=True):
        badge = q["badge"]
        quality_summary[badge] = quality_summary.get(badge, 0) + 1
        days_list.append({"tokyo_date": d_str, **q})

    return {
        "file_path": str(out_file),
        "label": dataset.label,
        "total_bars": len(dataset.candles),
        "date_range": {
            "start": dataset.start_date.isoformat() if dataset.start_date else None,
            "end": dataset.end_date.isoformat() if dataset.end_date else None,
        },
        "quality_summary": quality_summary,
        "days": days_list,
    }
