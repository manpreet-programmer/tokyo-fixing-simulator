"""Thread-safe SQLite storage (WAL mode, process-wide lock) for Tokyo Fixing Sim."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import DB_PATH, DEFAULT_SETTINGS, UTC, validate_settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL,
    tokyo_date TEXT NOT NULL,
    state TEXT NOT NULL,
    balance_before REAL NOT NULL,
    balance_after REAL NOT NULL,
    gross_pl REAL NOT NULL,
    costs REAL NOT NULL,
    net_pl REAL NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE(mode, tokyo_date)
);

CREATE TABLE IF NOT EXISTS backtest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ticks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date TEXT NOT NULL,
    ts TEXT NOT NULL,
    price REAL NOT NULL,
    source TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ticks_session_ts ON ticks(session_date, ts);

CREATE TABLE IF NOT EXISTS notes (
    tokyo_date TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class Storage:
    """SQLite persistence layer with WAL mode and one process-wide reentrant lock."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path or DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(SCHEMA_SQL)
            for key, default_val in DEFAULT_SETTINGS.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, json.dumps(default_val)),
                )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── Settings ─────────────────────────────────────────────────────────────

    def get_settings(self) -> dict[str, float]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            out = dict(DEFAULT_SETTINGS)
            for row in rows:
                if row["key"] in DEFAULT_SETTINGS:
                    try:
                        out[row["key"]] = float(json.loads(row["value"]))
                    except (ValueError, TypeError):
                        out[row["key"]] = DEFAULT_SETTINGS[row["key"]]
            return out

    def update_settings(self, updates: dict[str, Any]) -> dict[str, float]:
        with self._lock:
            current = self.get_settings()
            validated = validate_settings(updates, base=current)
            for key, val in validated.items():
                self._conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(val)),
                )
            self._conn.commit()
            return validated

    # ── Sessions ─────────────────────────────────────────────────────────────

    def _row_to_session(self, row: sqlite3.Row) -> dict:
        payload = json.loads(row["payload"])
        payload.update(
            {
                "id": row["id"],
                "mode": row["mode"],
                "tokyo_date": row["tokyo_date"],
                "state": row["state"],
                "balance_before": row["balance_before"],
                "balance_after": row["balance_after"],
                "gross_pl": row["gross_pl"],
                "costs": row["costs"],
                "net_pl": row["net_pl"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        )
        return payload

    def upsert_session(self, session: dict) -> dict:
        mode = session["mode"]
        tokyo_date = session["tokyo_date"]
        now = _now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT id, created_at FROM sessions WHERE mode = ? AND tokyo_date = ?",
                (mode, tokyo_date),
            ).fetchone()
            created_at = existing["created_at"] if existing else session.get("created_at", now)
            updated_at = session.get("updated_at", now)
            payload_dict = dict(session)
            payload_dict["created_at"] = created_at
            payload_dict["updated_at"] = updated_at
            payload_json = json.dumps(payload_dict)

            self._conn.execute(
                """
                INSERT INTO sessions (
                    mode, tokyo_date, state, balance_before, balance_after,
                    gross_pl, costs, net_pl, created_at, updated_at, payload
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mode, tokyo_date) DO UPDATE SET
                    state = excluded.state,
                    balance_before = excluded.balance_before,
                    balance_after = excluded.balance_after,
                    gross_pl = excluded.gross_pl,
                    costs = excluded.costs,
                    net_pl = excluded.net_pl,
                    updated_at = excluded.updated_at,
                    payload = excluded.payload
                """,
                (
                    mode,
                    tokyo_date,
                    session["state"],
                    float(session["balance_before"]),
                    float(session["balance_after"]),
                    float(session["gross_pl"]),
                    float(session["costs"]),
                    float(session["net_pl"]),
                    created_at,
                    updated_at,
                    payload_json,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE mode = ? AND tokyo_date = ?",
                (mode, tokyo_date),
            ).fetchone()
            return self._row_to_session(row)

    def get_session(self, mode: str, tokyo_date: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE mode = ? AND tokyo_date = ?",
                (mode, tokyo_date),
            ).fetchone()
            return self._row_to_session(row) if row else None

    def get_session_by_id(self, session_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            return self._row_to_session(row) if row else None

    def list_sessions(self, mode: str | None = None) -> list[dict]:
        with self._lock:
            if mode and mode != "all":
                rows = self._conn.execute(
                    "SELECT * FROM sessions WHERE mode = ? ORDER BY tokyo_date ASC",
                    (mode,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM sessions ORDER BY tokyo_date ASC, mode ASC"
                ).fetchall()
            return [self._row_to_session(r) for r in rows]

    def replace_backtest_sessions(self, sessions: list[dict]) -> None:
        """Replace mode='backtest' sessions atomically with the latest backtest run."""
        now = _now_iso()
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE mode = 'backtest'")
            for s in sessions:
                payload_dict = dict(s)
                payload_dict["mode"] = "backtest"
                payload_dict.setdefault("created_at", now)
                payload_dict["updated_at"] = now
                self._conn.execute(
                    """
                    INSERT INTO sessions (
                        mode, tokyo_date, state, balance_before, balance_after,
                        gross_pl, costs, net_pl, created_at, updated_at, payload
                    ) VALUES ('backtest', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        s["tokyo_date"],
                        s["state"],
                        float(s["balance_before"]),
                        float(s["balance_after"]),
                        float(s["gross_pl"]),
                        float(s["costs"]),
                        float(s["net_pl"]),
                        payload_dict["created_at"],
                        payload_dict["updated_at"],
                        json.dumps(payload_dict),
                    ),
                )
            self._conn.commit()

    def clear_sessions(self, mode: str = "all") -> int:
        with self._lock:
            if mode == "all":
                cur = self._conn.execute("DELETE FROM sessions")
                self._conn.execute("DELETE FROM ticks")
            elif mode in ("live", "replay", "backtest"):
                cur = self._conn.execute(
                    "DELETE FROM sessions WHERE mode = ?", (mode,)
                )
            else:
                raise ValueError(
                    f"Invalid mode '{mode}'. Use live, replay, backtest, or all."
                )
            self._conn.commit()
            return cur.rowcount

    def compute_balance(self, mode: str, starting_balance: float | None = None) -> float:
        """Balance = starting balance + sum(net_pl of every completed session in mode)."""
        with self._lock:
            start = (
                float(starting_balance)
                if starting_balance is not None
                else float(self.get_settings()["starting_balance"])
            )
            row = self._conn.execute(
                "SELECT COALESCE(SUM(net_pl), 0.0) AS total_net FROM sessions "
                "WHERE mode = ? AND state = 'SESSION_COMPLETED'",
                (mode,),
            ).fetchone()
            return start + float(row["total_net"])

    # ── Backtest runs ────────────────────────────────────────────────────────

    def save_backtest_run(self, label: str, payload: dict) -> dict:
        now = _now_iso()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO backtest_runs (label, created_at, payload) VALUES (?, ?, ?)",
                (label, now, json.dumps(payload)),
            )
            self._conn.commit()
            return {"id": cur.lastrowid, "label": label, "created_at": now}

    def list_backtest_runs(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, label, created_at, payload FROM backtest_runs "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                data = json.loads(r["payload"])
                summary = data.get("summary", {})
                out.append(
                    {
                        "id": r["id"],
                        "label": r["label"],
                        "created_at": r["created_at"],
                        "is_synthetic": data.get("is_synthetic", False),
                        "completed_sessions": summary.get("completed_sessions", 0),
                        "total_net_pl": summary.get("total_net_pl", 0.0),
                        "ending_balance": summary.get("ending_balance", 0.0),
                    }
                )
            return out

    def get_latest_backtest_run(self) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, label, created_at, payload FROM backtest_runs "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            payload = json.loads(row["payload"])
            payload["run_id"] = row["id"]
            payload["run_created_at"] = row["created_at"]
            return payload

    def get_backtest_run(self, run_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, label, created_at, payload FROM backtest_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if not row:
                return None
            payload = json.loads(row["payload"])
            payload["run_id"] = row["id"]
            payload["run_created_at"] = row["created_at"]
            return payload

    # ── Ticks (for Rewind) ───────────────────────────────────────────────────

    def record_tick(
        self, session_date: str, ts_utc_iso: str, price: float, source: str
    ) -> bool:
        """Record a tick inside 09:20–10:40 JST, skipping exact duplicate (date, ts, source)."""
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM ticks WHERE session_date = ? AND ts = ? AND source = ? LIMIT 1",
                (session_date, ts_utc_iso, source),
            ).fetchone()
            if existing:
                return False
            self._conn.execute(
                "INSERT INTO ticks (session_date, ts, price, source) VALUES (?, ?, ?, ?)",
                (session_date, ts_utc_iso, float(price), source),
            )
            self._conn.commit()
            return True

    def list_tick_dates(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_date, COUNT(*) AS count, MIN(ts) AS first_ts, "
                "MAX(ts) AS last_ts, MAX(source) AS source "
                "FROM ticks GROUP BY session_date ORDER BY session_date DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_ticks(self, session_date: str, source: str | None = None) -> list[dict]:
        with self._lock:
            if source:
                rows = self._conn.execute(
                    "SELECT session_date, ts, price, source FROM ticks "
                    "WHERE session_date = ? AND source = ? ORDER BY ts ASC, id ASC",
                    (session_date, source),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT session_date, ts, price, source FROM ticks "
                    "WHERE session_date = ? ORDER BY ts ASC, id ASC",
                    (session_date,),
                ).fetchall()
            return [dict(r) for r in rows]

    def clear_ticks_for_date(self, session_date: str, source: str | None = None) -> None:
        with self._lock:
            if source:
                self._conn.execute(
                    "DELETE FROM ticks WHERE session_date = ? AND source = ?",
                    (session_date, source),
                )
            else:
                self._conn.execute(
                    "DELETE FROM ticks WHERE session_date = ?",
                    (session_date,),
                )
            self._conn.commit()

    # ── Notes (session journal) ──────────────────────────────────────────────

    def get_note(self, tokyo_date: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT tokyo_date, text, updated_at FROM notes WHERE tokyo_date = ?",
                (tokyo_date,),
            ).fetchone()
            return dict(row) if row else None

    def get_all_notes(self) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT tokyo_date, text, updated_at FROM notes ORDER BY tokyo_date DESC"
            ).fetchall()
            return {r["tokyo_date"]: dict(r) for r in rows}

    def set_note(self, tokyo_date: str, text: str) -> dict:
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO notes (tokyo_date, text, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(tokyo_date) DO UPDATE SET text = excluded.text, updated_at = excluded.updated_at",
                (tokyo_date, text, now),
            )
            self._conn.commit()
            return {"tokyo_date": tokyo_date, "text": text, "updated_at": now}

    # ── Full JSON Backup / Restore ───────────────────────────────────────────

    def export_backup(self) -> dict:
        with self._lock:
            settings = self.get_settings()
            sessions = [
                {
                    "mode": r["mode"],
                    "tokyo_date": r["tokyo_date"],
                    "state": r["state"],
                    "balance_before": r["balance_before"],
                    "balance_after": r["balance_after"],
                    "gross_pl": r["gross_pl"],
                    "costs": r["costs"],
                    "net_pl": r["net_pl"],
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                    "payload": json.loads(r["payload"]),
                }
                for r in self._conn.execute("SELECT * FROM sessions ORDER BY id ASC").fetchall()
            ]
            runs = [
                {
                    "label": r["label"],
                    "created_at": r["created_at"],
                    "payload": json.loads(r["payload"]),
                }
                for r in self._conn.execute(
                    "SELECT * FROM backtest_runs ORDER BY id ASC"
                ).fetchall()
            ]
            ticks = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT session_date, ts, price, source FROM ticks ORDER BY id ASC"
                ).fetchall()
            ]
            notes = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT tokyo_date, text, updated_at FROM notes ORDER BY tokyo_date ASC"
                ).fetchall()
            ]
            return {
                "app": "tokyo-fixing-sim",
                "schema_version": 2,
                "exported_at": _now_iso(),
                "settings": settings,
                "sessions": sessions,
                "backtest_runs": runs,
                "ticks": ticks,
                "notes": notes,
            }

    def restore_backup(self, data: dict) -> dict:
        if not isinstance(data, dict) or data.get("app") != "tokyo-fixing-sim":
            raise ValueError(
                "This file is not a valid Tokyo Fixing Sim backup JSON."
            )
        if "settings" in data and isinstance(data["settings"], dict):
            validated_settings = validate_settings(data["settings"])
        else:
            validated_settings = dict(DEFAULT_SETTINGS)

        sessions = data.get("sessions", [])
        runs = data.get("backtest_runs", [])
        ticks = data.get("ticks", [])
        notes = data.get("notes", [])
        if not all(isinstance(x, list) for x in (sessions, runs, ticks, notes)):
            raise ValueError("Backup JSON arrays are malformed.")

        with self._lock:
            try:
                self._conn.execute("BEGIN")
                self._conn.execute("DELETE FROM settings")
                self._conn.execute("DELETE FROM sessions")
                self._conn.execute("DELETE FROM backtest_runs")
                self._conn.execute("DELETE FROM ticks")
                self._conn.execute("DELETE FROM notes")

                for key, val in validated_settings.items():
                    self._conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?)",
                        (key, json.dumps(val)),
                    )
                for s in sessions:
                    self._conn.execute(
                        """
                        INSERT INTO sessions (
                            mode, tokyo_date, state, balance_before, balance_after,
                            gross_pl, costs, net_pl, created_at, updated_at, payload
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            s["mode"],
                            s["tokyo_date"],
                            s["state"],
                            float(s["balance_before"]),
                            float(s["balance_after"]),
                            float(s["gross_pl"]),
                            float(s["costs"]),
                            float(s["net_pl"]),
                            s["created_at"],
                            s["updated_at"],
                            json.dumps(s["payload"]),
                        ),
                    )
                for r in runs:
                    self._conn.execute(
                        "INSERT INTO backtest_runs (label, created_at, payload) VALUES (?, ?, ?)",
                        (r["label"], r["created_at"], json.dumps(r["payload"])),
                    )
                for t in ticks:
                    self._conn.execute(
                        "INSERT INTO ticks (session_date, ts, price, source) VALUES (?, ?, ?, ?)",
                        (t["session_date"], t["ts"], float(t["price"]), t["source"]),
                    )
                for n in notes:
                    self._conn.execute(
                        "INSERT INTO notes (tokyo_date, text, updated_at) VALUES (?, ?, ?)",
                        (n["tokyo_date"], n["text"], n["updated_at"]),
                    )
                self._conn.commit()
            except Exception as exc:
                self._conn.rollback()
                raise ValueError(f"Backup restore failed and was rolled back: {exc}") from exc

        return {
            "settings_restored": len(validated_settings),
            "sessions_restored": len(sessions),
            "backtest_runs_restored": len(runs),
            "ticks_restored": len(ticks),
            "notes_restored": len(notes),
        }
