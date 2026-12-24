"""FastAPI server: dashboard, REST API and a WebSocket push channel.

Run with:  python run.py     (or: uvicorn app.server:app --port 8770)
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import analysis as analysis_mod
from . import backtest as backtest_mod
from . import calendar_utils as cal
from . import storage
from .config import (APP_NAME, APP_VERSION, BUILD_STAMP, SAMPLE_DIR, STATIC_DIR,
                     load_env_config)
from .csvdata import load_candles
from .engine import Engine, STATE_COMPLETED
from .market import MarketService

ENV = load_env_config()
MARKET = MarketService(ENV)
# Replay sessions are stored in their own bucket so they never mix with live ones.
ENGINE = Engine(MARKET, ENV, mode="replay" if ENV.data_source == "replay" else "live")

_broadcast_lock = threading.Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    MARKET.start()
    task = asyncio.create_task(_engine_loop())
    yield
    task.cancel()
    MARKET.stop()


async def _engine_loop() -> None:
    while True:
        try:
            ENGINE.step(MARKET.clock())
        except Exception as exc:  # keep the loop alive, surface the error in logs
            print(f"[engine] step failed: {exc!r}")
        await asyncio.sleep(0.5)


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)


# --------------------------------------------------------------------------- #
# views
# --------------------------------------------------------------------------- #
def _snapshot() -> dict[str, Any]:
    snap = ENGINE.snapshot(MARKET.clock())
    snap["app"] = {"name": APP_NAME, "version": APP_VERSION, "build": BUILD_STAMP}
    snap["env"] = {
        "data_source": ENV.data_source,
        "transport": ENV.td_transport if ENV.data_source == "twelvedata" else ENV.data_source,
        "symbol": ENV.td_symbol,
        "has_api_key": bool(ENV.td_api_key),
        "poll_fast_seconds": ENV.poll_fast_seconds,
        "poll_idle_seconds": ENV.poll_idle_seconds,
        "stale_after_seconds": ENV.stale_after_seconds,
        "entry_grace_seconds": ENV.entry_grace_seconds,
        "replay_speed": ENV.replay_speed if ENV.data_source == "replay" else None,
    }
    return snap


@app.get("/api/state")
def api_state() -> dict[str, Any]:
    return _snapshot()


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    status = MARKET.snapshot(MARKET.clock())
    return {
        "ok": True,
        "version": APP_VERSION,
        "data_source": ENV.data_source,
        "market_status": status["status"],
        "price": status["price"],
        "engine_state": ENGINE.snapshot(MARKET.clock())["state"],
        "tokyo_time": cal.tokyo_now().isoformat(),
    }


@app.get("/api/version")
def api_version() -> dict[str, Any]:
    return {"name": APP_NAME, "version": APP_VERSION, "build": BUILD_STAMP}


@app.get("/api/settings")
def api_settings() -> dict[str, Any]:
    return storage.get_settings()


@app.post("/api/settings")
async def api_settings_update(request: Request) -> dict[str, Any]:
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, "Expected a JSON object of settings.")
    try:
        return storage.update_settings(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/feed/restart")
def api_feed_restart() -> dict[str, Any]:
    MARKET.restart()
    return {"ok": True, "feed": MARKET.snapshot()["feed"]}


# --------------------------------------------------------------------------- #
# sessions
# --------------------------------------------------------------------------- #
@app.get("/api/sessions")
def api_sessions(mode: str = Query("live", pattern="^(live|replay|all)$"),
                 limit: int = 200) -> dict[str, Any]:
    rows = storage.list_sessions(None if mode == "all" else mode, limit=limit)
    return {"mode": mode, "count": len(rows), "sessions": rows}


@app.get("/api/sessions/{mode}/{tokyo_date}")
def api_session(mode: str, tokyo_date: str) -> dict[str, Any]:
    row = storage.get_session(mode, tokyo_date)
    if not row:
        raise HTTPException(404, "No such session.")
    return row


@app.get("/api/sessions.csv")
def api_sessions_csv(mode: str = Query("live", pattern="^(live|replay|all)$")) -> Response:
    rows = storage.list_sessions(None if mode == "all" else mode, limit=5000)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "mode", "tokyo_date", "state", "settlement", "balance_before", "balance_after",
        "t1_status", "t1_entry_time", "t1_entry_price", "t1_exit_time", "t1_exit_price",
        "t1_net_pl", "t2_status", "t2_entry_time", "t2_entry_price", "t2_exit_time",
        "t2_exit_price", "t2_net_pl", "gross_pl", "costs", "net_pl", "warnings",
    ])
    for s in rows:
        trades = s.get("trades") or [{}, {}]
        t1 = trades[0] if len(trades) > 0 else {}
        t2 = trades[1] if len(trades) > 1 else {}
        writer.writerow([
            s.get("mode"), s.get("tokyo_date"), s.get("state"), s.get("settlement"),
            s.get("balance_before"), s.get("balance_after"),
            t1.get("status"), t1.get("actual_entry"), t1.get("entry_mid"),
            t1.get("actual_exit"), t1.get("exit_mid"), t1.get("net_pl"),
            t2.get("status"), t2.get("actual_entry"), t2.get("entry_mid"),
            t2.get("actual_exit"), t2.get("exit_mid"), t2.get("net_pl"),
            s.get("gross_pl"), s.get("costs"), s.get("net_pl"),
            " | ".join(s.get("warnings") or []),
        ])
    filename = f"tokyo-fixing-sessions-{mode}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/sessions/clear")
async def api_sessions_clear(request: Request) -> dict[str, Any]:
    payload = await request.json()
    if not payload.get("confirm"):
        raise HTTPException(400, "Pass {\"confirm\": true} to delete stored sessions.")
    mode = payload.get("mode", "replay")
    if mode not in ("live", "replay", "all"):
        raise HTTPException(400, "mode must be live, replay or all")
    deleted = storage.delete_sessions(None if mode == "all" else mode)
    if mode in ("live", "all"):
        ENGINE.session = None
        ENGINE.state = "NOT_SETTLEMENT"
    return {"ok": True, "deleted": deleted}


# --------------------------------------------------------------------------- #
# backtest
# --------------------------------------------------------------------------- #
def _run_backtest_file(path: str, tz: str, label: str = "") -> dict[str, Any]:
    candles, meta = load_candles(path, tz)
    settings = storage.get_settings()
    result = backtest_mod.run_backtest(candles, meta, settings, label=label)
    result["run_id"] = storage.save_backtest(result, label or meta.get("file", ""))
    result["run_created_at"] = datetime.now(timezone.utc).isoformat()
    return result


@app.post("/api/backtest")
async def api_backtest(request: Request, filename: str = Query(""), tz: str = Query("UTC"),
                       label: str = Query("")) -> dict[str, Any]:
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        payload = await request.json()
        path = payload.get("path") or ""
        tz = payload.get("tz", tz)
        label = payload.get("label", label)
        if not path:
            raise HTTPException(400, "Provide a file upload, or a JSON body with a 'path' to a local CSV.")
        if not Path(path).exists():
            raise HTTPException(400, f"File not found: {path}")
        try:
            return _run_backtest_file(path, tz, label)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    raw = await request.body()
    if not raw:
        raise HTTPException(400, "Empty upload.")
    try:
        candles, meta = load_candles(io.BytesIO(raw), tz)
        meta["file"] = filename or "upload.csv"
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    settings = storage.get_settings()
    result = backtest_mod.run_backtest(candles, meta, settings, label=label or meta["file"])
    result["run_id"] = storage.save_backtest(result, label or meta["file"])
    result["run_created_at"] = datetime.now(timezone.utc).isoformat()
    return result


@app.post("/api/backtest/sample")
def api_backtest_sample(tz: str = Query("UTC")) -> dict[str, Any]:
    sample = SAMPLE_DIR / "SYNTHETIC_usdjpy_5m_sample.csv"
    if not sample.exists():
        raise HTTPException(404, "Bundled sample file is missing.")
    try:
        return _run_backtest_file(str(sample), tz)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/backtest/latest")
def api_backtest_latest() -> dict[str, Any]:
    latest = storage.latest_backtest()
    if not latest:
        return {"available": False}
    latest["available"] = True
    return latest


# --------------------------------------------------------------------------- #
# analysis
# --------------------------------------------------------------------------- #
@app.get("/api/analysis")
def api_analysis() -> dict[str, Any]:
    live = storage.list_sessions(mode="live", limit=5000)
    replay = storage.list_sessions(mode="replay", limit=5000)
    bt = storage.latest_backtest()
    today = cal.tokyo_now(MARKET.clock()).date().isoformat()
    return analysis_mod.build_analysis(live, replay, bt, today=today)


# --------------------------------------------------------------------------- #
# websocket
# --------------------------------------------------------------------------- #
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    try:
        while True:
            await ws.send_text(json.dumps(_snapshot(), default=str))
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        return
    except Exception:
        return


# --------------------------------------------------------------------------- #
# static
# --------------------------------------------------------------------------- #
@app.get("/sample/{name}")
def sample_file(name: str) -> FileResponse:
    path = SAMPLE_DIR / name
    if not path.exists() or path.parent != SAMPLE_DIR:
        raise HTTPException(404, "Not found.")
    return FileResponse(path, media_type="text/csv", filename=name)


app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
