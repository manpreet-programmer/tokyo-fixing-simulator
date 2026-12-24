"""Environment configuration, constants, and settings validation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
SAMPLE_DIR = ROOT_DIR / "sample_data"
HISTORY_DIR = DATA_DIR / "history"
STATIC_DIR = ROOT_DIR / "static"
DB_PATH = DATA_DIR / "tokyo_fixing.sqlite3"
HOLIDAYS_PATH = DATA_DIR / "holidays.txt"
SAMPLE_CSV_PATH = SAMPLE_DIR / "SYNTHETIC_usdjpy_5m_sample.csv"

PAIR = "USD/JPY"
PIP = 0.01

JST = ZoneInfo("Asia/Tokyo")
IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")

# Scheduled session times in Asia/Tokyo (HH, MM)
RECORD_START_HM = (9, 20)
T1_ENTRY_HM = (9, 30)
T1_EXIT_HM = (9, 55)
T2_ENTRY_HM = (9, 55)
T2_EXIT_HM = (10, 30)
RECORD_END_HM = (10, 40)

NOMINAL_SETTLEMENT_DAYS = (5, 10, 15, 20, 25, 30)

# Default runtime settings and valid inclusive ranges
DEFAULT_SETTINGS: dict[str, float] = {
    "starting_balance": 100.00,
    "notional_fraction": 1.0,
    "spread_pips": 1.0,
    "slippage_pips": 0.2,
    "commission": 0.00,
    "stop_loss_pct": 0.5,
    "usd_inr_rate": 84.0,
}

SETTINGS_RULES: dict[str, tuple[float, float, str]] = {
    "starting_balance": (1.0, 10_000_000.0, "Starting balance (USD)"),
    "notional_fraction": (0.01, 1.0, "Notional fraction (no leverage, max 1.0)"),
    "spread_pips": (0.0, 50.0, "Spread (pips)"),
    "slippage_pips": (0.0, 50.0, "Slippage per side (pips)"),
    "commission": (0.0, 500.0, "Commission per round-turn (USD)"),
    "stop_loss_pct": (0.05, 20.0, "Stop loss (%)"),
    "usd_inr_rate": (1.0, 500.0, "USD to INR approximate rate"),
}


def load_dotenv(env_path: Path | None = None) -> None:
    """Minimal .env reader that does not override already-set environment variables."""
    path = env_path or (ROOT_DIR / ".env")
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float, minimum: float = 0.01) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


@dataclass(frozen=True)
class AppConfig:
    data_source: str
    twelvedata_api_key: str
    twelvedata_transport: str
    poll_interval_active_s: int
    poll_interval_idle_s: int
    stale_threshold_s: int
    entry_grace_s: int
    replay_file: str
    replay_speed: float
    replay_start_date: str
    host: str
    port: int
    db_path: Path
    holidays_path: Path

    @property
    def book_mode(self) -> str:
        """Separate book for live vs replay."""
        return "replay" if self.data_source == "replay" else "live"


def load_config() -> AppConfig:
    load_dotenv()
    data_source = os.environ.get("DATA_SOURCE", "twelvedata").strip().lower()
    if data_source not in ("twelvedata", "replay", "none"):
        data_source = "none"
    transport = os.environ.get("TWELVEDATA_TRANSPORT", "rest").strip().lower()
    if transport not in ("rest", "ws"):
        transport = "rest"
    return AppConfig(
        data_source=data_source,
        twelvedata_api_key=os.environ.get("TWELVEDATA_API_KEY", "").strip(),
        twelvedata_transport=transport,
        poll_interval_active_s=_env_int("POLL_INTERVAL_ACTIVE_S", 15, minimum=5),
        poll_interval_idle_s=_env_int("POLL_INTERVAL_IDLE_S", 300, minimum=15),
        stale_threshold_s=_env_int("STALE_THRESHOLD_S", 180, minimum=10),
        entry_grace_s=_env_int("ENTRY_GRACE_S", 120, minimum=10),
        replay_file=os.environ.get(
            "REPLAY_FILE", str(SAMPLE_CSV_PATH.relative_to(ROOT_DIR))
        ).strip(),
        replay_speed=_env_float("REPLAY_SPEED", 300.0, minimum=1.0),
        replay_start_date=os.environ.get("REPLAY_START_DATE", "").strip(),
        host=os.environ.get("HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=_env_int("PORT", 8770, minimum=1),
        db_path=DB_PATH,
        holidays_path=HOLIDAYS_PATH,
    )


def validate_settings(
    updates: dict[str, Any], base: dict[str, float] | None = None
) -> dict[str, float]:
    """Validate partial or full settings dictionary. Raises ValueError with plain text."""
    result = dict(DEFAULT_SETTINGS if base is None else base)
    for key, raw_val in updates.items():
        if key not in SETTINGS_RULES:
            allowed = ", ".join(SETTINGS_RULES.keys())
            raise ValueError(f"Unknown setting '{key}'. Allowed settings: {allowed}.")
        low, high, label = SETTINGS_RULES[key]
        if isinstance(raw_val, bool):
            raise ValueError(f"{label} must be a number between {low} and {high}.")
        try:
            num = float(raw_val)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"{label} received invalid value {raw_val!r}. Enter a number between {low} and {high}."
            ) from exc
        if not (num == num) or num in (float("inf"), float("-inf")):
            raise ValueError(f"{label} must be a finite number between {low} and {high}.")
        if num < low or num > high:
            raise ValueError(
                f"{label} value {num:g} is out of range. Enter a value between {low:g} and {high:g}."
            )
        result[key] = round(num, 6)
    return result
