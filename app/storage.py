"""Local SQLite persistence: settings, live/replay sessions, backtest runs.

Everything survives a restart. WAL mode + a process-wide lock keeps the
background market thread and the HTTP handlers from colliding.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from .config import DB_PATH, RUNTIME_DEFAULTS, RUNTIME_LIMITS

_LOCK = threading.RLock()
_CONN: sqlite3.Connection | None = None


def _connect() -> sqlite3.Connection:
    global _CONN
    if _CONN is None:
        _CONN = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        _CONN.row_factory = sqlite3.Row
        _CONN.execute("PRAGMA journal_mode=WAL")
        _CONN.execute("PRAGMA synchronous=NORMAL")
        _init(_CONN)
    return _CONN


def _init(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            id             TEXT PRIMARY KEY,
            mode           TEXT NOT NULL,          -- live | replay
            tokyo_date     TEXT NOT NULL,
            state          TEXT NOT NULL,
            balance_before REAL,
            balance_after  REAL,
            gross_pl       REAL,
            costs          REAL,
            net_pl         REAL,
            created_at     TEXT NOT NULL,
            updated_at     TEXT NOT NULL,
            payload        TEXT NOT NULL,
            UNIQUE(mode, tokyo_date)
        );
        CREATE TABLE IF NOT EXISTS backtest_runs (
            id         TEXT PRIMARY KEY,
            label      TEXT,
            created_at TEXT NOT NULL,
            payload    TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_mode_date ON sessions(mode, tokyo_date);
        """
    )
    conn.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #
def get_settings() -> dict[str, Any]:
    with _LOCK:
        conn = _connect()
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        stored = {r["key"]: json.loads(r["value"]) for r in rows}
    out = dict(RUNTIME_DEFAULTS)
    out.update({k: v for k, v in stored.items() if k in RUNTIME_DEFAULTS})
    return out


def update_settings(changes: dict[str, Any]) -> dict[str, Any]:
    """Validate and persist runtime settings. Raises ValueError on bad input."""
    clean: dict[str, float] = {}
    for key, raw in changes.items():
        if key not in RUNTIME_DEFAULTS:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a number")
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(f"{key} must be a finite number")
        lo, hi = RUNTIME_LIMITS[key]
        if not (lo <= value <= hi):
            raise ValueError(f"{key} must be between {lo} and {hi}")
        clean[key] = value
    with _LOCK:
        conn = _connect()
        for key, value in clean.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )
        conn.commit()
    return get_settings()


# --------------------------------------------------------------------------- #
# sessions
# --------------------------------------------------------------------------- #
def save_session(session: dict[str, Any]) -> None:
    payload = json.dumps(session, default=str)
    with _LOCK:
        conn = _connect()
        conn.execute(
            """
            INSERT INTO sessions(id, mode, tokyo_date, state, balance_before, balance_after,
                                 gross_pl, costs, net_pl, created_at, updated_at, payload)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(mode, tokyo_date) DO UPDATE SET
                state=excluded.state, balance_before=excluded.balance_before,
                balance_after=excluded.balance_after, gross_pl=excluded.gross_pl,
                costs=excluded.costs, net_pl=excluded.net_pl,
                updated_at=excluded.updated_at, payload=excluded.payload
            """,
            (
                session.get("id") or str(uuid.uuid4()),
                session.get("mode", "live"),
                session.get("tokyo_date", ""),
                session.get("state", ""),
                session.get("balance_before"),
                session.get("balance_after"),
                session.get("gross_pl"),
                session.get("costs"),
                session.get("net_pl"),
                session.get("created_at") or _now(),
                _now(),
                payload,
            ),
        )
        conn.commit()


def get_session(mode: str, tokyo_date: str) -> dict[str, Any] | None:
    with _LOCK:
        conn = _connect()
        row = conn.execute(
            "SELECT payload FROM sessions WHERE mode=? AND tokyo_date=?", (mode, tokyo_date)
        ).fetchone()
    return json.loads(row["payload"]) if row else None


def list_sessions(mode: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    with _LOCK:
        conn = _connect()
        if mode:
            rows = conn.execute(
                "SELECT payload FROM sessions WHERE mode=? ORDER BY tokyo_date DESC LIMIT ?",
                (mode, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT payload FROM sessions ORDER BY tokyo_date DESC LIMIT ?", (limit,)
            ).fetchall()
    return [json.loads(r["payload"]) for r in rows]


def delete_sessions(mode: str | None = None) -> int:
    with _LOCK:
        conn = _connect()
        cur = conn.execute("DELETE FROM sessions WHERE mode=?" if mode else "DELETE FROM sessions",
                           (mode,) if mode else ())
        conn.commit()
    return cur.rowcount


def latest_balance(mode: str = "live") -> float:
    """Balance carried forward from the most recent completed session."""
    rows = list_sessions(mode=mode, limit=50)
    for s in rows:
        if s.get("state") == "SESSION_COMPLETED" and s.get("balance_after") is not None:
            return float(s["balance_after"])
    return float(get_settings()["starting_balance"])


# --------------------------------------------------------------------------- #
# backtest runs
# --------------------------------------------------------------------------- #
def save_backtest(result: dict[str, Any], label: str = "") -> str:
    run_id = str(uuid.uuid4())
    with _LOCK:
        conn = _connect()
        conn.execute(
            "INSERT INTO backtest_runs(id, label, created_at, payload) VALUES(?,?,?,?)",
            (run_id, label, _now(), json.dumps(result, default=str)),
        )
        conn.commit()
    return run_id


def latest_backtest() -> dict[str, Any] | None:
    with _LOCK:
        conn = _connect()
        row = conn.execute(
            "SELECT id, created_at, payload FROM backtest_runs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    if not row:
        return None
    data = json.loads(row["payload"])
    data["run_id"] = row["id"]
    data["run_created_at"] = row["created_at"]
    return data
