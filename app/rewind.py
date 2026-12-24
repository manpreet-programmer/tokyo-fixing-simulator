"""Rewind: replay recorded tick tape (09:20–10:40 JST) through an isolated engine."""

from __future__ import annotations

import tempfile
from datetime import datetime
from pathlib import Path

from app.config import HOLIDAYS_PATH, JST, UTC
from app.engine import TradingEngine
from app.market import Quote
from app.storage import Storage


def replay_tick_tape(
    ticks: list[dict],
    settings: dict[str, float],
    balance_before: float | None = None,
    stale_threshold_s: int = 180,
    entry_grace_s: int = 120,
    holidays_path: Path | None = None,
    mode: str = "replay",
) -> dict:
    """Replay recorded ticks step-by-step in an isolated temporary DB and capture events.

    Reproduces the exact decisions and P/L of the engine that recorded those ticks.
    """
    if not ticks:
        raise ValueError("No recorded ticks found for this date.")

    sorted_ticks = sorted(ticks, key=lambda t: t["ts"])
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_storage = Storage(Path(tmpdir) / "rewind.sqlite3")
        try:
            init_settings = dict(settings)
            if balance_before is not None:
                init_settings["starting_balance"] = float(balance_before)
            tmp_storage.update_settings(init_settings)

            engine = TradingEngine(
                storage=tmp_storage,
                mode=mode,
                stale_threshold_s=stale_threshold_s,
                entry_grace_s=entry_grace_s,
                holidays_path=holidays_path or HOLIDAYS_PATH,
                record_ticks=False,
            )

            timeline: list[dict] = []
            final_result: dict | None = None
            for tick in sorted_ticks:
                ts_utc = datetime.fromisoformat(tick["ts"].replace("Z", "+00:00")).astimezone(UTC)
                q = Quote(
                    price=float(tick["price"]),
                    ts=ts_utc,
                    source=str(tick.get("source", "recorded")),
                    provider_label="Recorded tick tape",
                    is_synthetic=True,
                )
                res = engine.step(ts_utc, q)
                evts = engine.pop_events()
                final_result = res
                timeline.append(
                    {
                        "ts_utc": ts_utc.isoformat(),
                        "hm_jst": ts_utc.astimezone(JST).strftime("%H:%M:%S"),
                        "price": float(tick["price"]),
                        "source": str(tick.get("source", "recorded")),
                        "state": res["state"],
                        "events": evts,
                    }
                )

            return {
                "banner": "Recorded, not live.",
                "trust": "provisional",
                "session_date": sorted_ticks[0]["session_date"],
                "tick_count": len(sorted_ticks),
                "timeline": timeline,
                "final_state": final_result["state"] if final_result else None,
                "session": final_result["session"] if final_result else None,
            }
        finally:
            tmp_storage.close()
