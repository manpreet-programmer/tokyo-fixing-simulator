"""Configuration for the Tokyo Fixing Strategy Simulator.

Two kinds of configuration:

* EnvConfig  - read from environment / .env file at start-up (secrets, provider choice).
* RUNTIME_DEFAULTS - the editable numbers the user can change in the dashboard.
  These are persisted in SQLite, not in the environment.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "Tokyo Fixing Strategy Simulator"
APP_VERSION = "1.1.0"
BUILD_STAMP = "build 1.1.0 - 2026-12-24"

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("TFS_DATA_DIR", str(BASE_DIR / "data")))
STATIC_DIR = BASE_DIR / "static"
SAMPLE_DIR = BASE_DIR / "sample_data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "tokyo_fixing.sqlite3"


def _env_str(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env_str(name)
    if not raw:
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = _env_str(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


@dataclass
class EnvConfig:
    # --- data source selection -------------------------------------------------
    # twelvedata : real provider (needs TWELVEDATA_API_KEY)
    # replay     : replays a local CSV of real historical prices at speed. Clearly
    #              labelled REPLAY in the UI; it is NOT live market data.
    # none       : no feed. The app runs and reports "market data unavailable".
    data_source: str = "twelvedata"
    td_api_key: str = ""
    td_transport: str = "poll"          # poll | ws
    td_symbol: str = "USD/JPY"
    poll_fast_seconds: int = 15         # inside the 09:25-10:35 Tokyo window
    poll_idle_seconds: int = 300        # rest of the day (protects free-tier credits)
    stale_after_seconds: int = 180      # older than this -> data shown as stale
    reconnect_backoff_seconds: int = 5
    max_backoff_seconds: int = 120
    # replay provider
    replay_file: str = ""
    replay_speed: float = 60.0          # 60 = one minute of data per second
    replay_loop: bool = True
    # server
    host: str = "127.0.0.1"
    port: int = 8770
    # strategy
    entry_grace_seconds: int = 120      # lateness accepted for an entry, else MISSED


def load_env_config() -> EnvConfig:
    cfg = EnvConfig()
    cfg.data_source = _env_str("DATA_SOURCE", cfg.data_source).lower()
    cfg.td_api_key = _env_str("TWELVEDATA_API_KEY")
    cfg.td_transport = _env_str("TWELVEDATA_TRANSPORT", cfg.td_transport).lower()
    cfg.td_symbol = _env_str("TWELVEDATA_SYMBOL", cfg.td_symbol)
    cfg.poll_fast_seconds = max(5, _env_int("POLL_FAST_SECONDS", cfg.poll_fast_seconds))
    cfg.poll_idle_seconds = max(30, _env_int("POLL_IDLE_SECONDS", cfg.poll_idle_seconds))
    cfg.stale_after_seconds = max(30, _env_int("STALE_AFTER_SECONDS", cfg.stale_after_seconds))
    cfg.reconnect_backoff_seconds = max(1, _env_int("RECONNECT_BACKOFF_SECONDS", cfg.reconnect_backoff_seconds))
    cfg.max_backoff_seconds = max(cfg.reconnect_backoff_seconds, _env_int("MAX_BACKOFF_SECONDS", cfg.max_backoff_seconds))
    cfg.replay_file = _env_str("REPLAY_FILE")
    cfg.replay_speed = max(0.1, _env_float("REPLAY_SPEED", cfg.replay_speed))
    cfg.replay_loop = _env_str("REPLAY_LOOP", "true").lower() not in ("0", "false", "no")
    cfg.host = _env_str("HOST", cfg.host)
    cfg.port = _env_int("PORT", cfg.port)
    cfg.entry_grace_seconds = max(0, _env_int("ENTRY_GRACE_SECONDS", cfg.entry_grace_seconds))
    # If a key is present but no source was chosen, use the real provider.
    if not os.environ.get("DATA_SOURCE") and cfg.td_api_key:
        cfg.data_source = "twelvedata"
    return cfg


# Editable in the dashboard. All money values are USD.
RUNTIME_DEFAULTS: dict[str, float] = {
    "starting_balance": 100.0,   # virtual USD, no leverage
    "notional_fraction": 1.0,    # fraction of current balance used as USD notional (<= 1.0, no leverage)
    "spread_pips": 1.0,          # USD/JPY pip = 0.01; 1.0 pip round-turn spread assumption
    "commission_usd": 0.0,       # per round-turn trade
    "slippage_pips": 0.2,        # estimated, applied on both entry and exit
    "stop_loss_pct": 0.5,        # original strategy rule
    "backtest_tz": 0.0,          # unused placeholder kept for schema stability
}

RUNTIME_LIMITS = {
    "starting_balance": (1.0, 10_000_000.0),
    "notional_fraction": (0.01, 1.0),
    "spread_pips": (0.0, 50.0),
    "commission_usd": (0.0, 100.0),
    "slippage_pips": (0.0, 50.0),
    "stop_loss_pct": (0.05, 20.0),
}

PIP_SIZE_USDJPY = 0.01
