"""FastAPI server: dashboard, REST API and a WebSocket push channel.

Run with:  python run.py     (or: uvicorn app.server:app --port 8770)
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from . import analysis as analysis_mod
from . import audit as audit_mod
from . import backtest as backtest_mod
from . import calendar_utils as cal
from . import costs as costs_mod
from . import history_download as history_mod
from . import quality as quality_mod
from . import reportcard as reportcard_mod
from . import rewind as rewind_mod
from . import seasonality as seasonality_mod
from . import storage
from . import variants as variants_mod
from .config import (APP_NAME, APP_VERSION, BUILD_STAMP, DATA_DIR, SAMPLE_DIR, STATIC_DIR,
                     load_env_config)
from .csvdata import load_candles
from .engine import Engine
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
def _store_backtest(result: dict[str, Any], raw: bytes, label: str) -> dict[str, Any]:
    """Save the run and a copy of the CSV it ran on (features 1, 2, 4, 8 re-read it)."""
    run_id = str(uuid.uuid4())
    try:
        result["source_csv"] = storage.save_backtest_csv(run_id, raw)
    except OSError as exc:  # disk problem: keep the result, note that it cannot be re-read
        result["source_csv"] = None
        result["source_csv_error"] = str(exc)
    result["run_id"] = storage.save_backtest(result, label, run_id=run_id)
    result["run_created_at"] = datetime.now(timezone.utc).isoformat()
    return result


def _run_backtest_file(path: str, tz: str, label: str = "") -> dict[str, Any]:
    raw = Path(path).read_bytes()
    candles, meta = load_candles(path, tz)
    settings = storage.get_settings()
    result = backtest_mod.run_backtest(candles, meta, settings, label=label)
    return _store_backtest(result, raw, label or meta.get("file", ""))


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
    return _store_backtest(result, raw, label or meta["file"])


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
# shared: reload the candles a backtest ran on
# --------------------------------------------------------------------------- #
def _run_and_candles(run_id: str | None) -> tuple[dict[str, Any], list[Any], dict[str, Any]]:
    run = storage.get_backtest(run_id) if run_id else storage.latest_backtest()
    if not run:
        raise HTTPException(404, "No backtest run stored yet - run one on the Backtest tab first.")
    path = storage.backtest_csv_path(run["run_id"])
    if not path:
        raise HTTPException(
            404,
            "The CSV for this run is not stored (runs made before v1.1 kept no copy). "
            "Run the backtest again to enable this.",
        )
    tz = (run.get("dataset") or {}).get("default_tz", "UTC")
    try:
        candles, meta = load_candles(str(path), tz)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return run, candles, meta


# --------------------------------------------------------------------------- #
# feature 1: blindfold audit
# --------------------------------------------------------------------------- #
@app.get("/api/audit/days")
def api_audit_days() -> dict[str, Any]:
    out: dict[str, Any] = {"backtest": None, "sessions": []}
    bt = storage.latest_backtest()
    if bt:
        out["backtest"] = {
            "run_id": bt["run_id"],
            "label": bt.get("label"),
            "dates": [s["tokyo_date"] for s in (bt.get("sessions") or [])],
            "has_csv": storage.backtest_csv_path(bt["run_id"]) is not None,
        }
    tape = {d["tokyo_date"] + "|" + d["mode"]: d["ticks"] for d in storage.tick_days()}
    for mode in ("live", "replay"):
        for s in storage.list_sessions(mode=mode, limit=200):
            if s.get("state") not in ("SESSION_COMPLETED", "SESSION_SKIPPED"):
                continue
            out["sessions"].append({
                "mode": mode,
                "tokyo_date": s["tokyo_date"],
                "state": s.get("state"),
                "ticks": tape.get(s["tokyo_date"] + "|" + mode, 0),
            })
    return out


@app.get("/api/audit/{source}/{tokyo_date}")
def api_audit(source: str, tokyo_date: str, reveal: int = 0) -> dict[str, Any]:
    if source not in ("backtest", "live", "replay"):
        raise HTTPException(400, "source must be backtest, live or replay")
    try:
        datetime.fromisoformat(tokyo_date)
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")
    if source == "backtest":
        run, candles, meta = _run_and_candles(None)
        session = None
        for s in run.get("sessions") or []:
            if s.get("tokyo_date") == tokyo_date:
                session = s
                break
        try:
            return audit_mod.build_backtest_audit(
                candles, float((meta or {}).get("interval_seconds") or 300),
                tokyo_date, reveal=bool(reveal), session=session)
        except ValueError as exc:
            raise HTTPException(404, str(exc))
    session = storage.get_session(source, tokyo_date)
    if not session:
        raise HTTPException(404, f"No stored {source} session for {tokyo_date}.")
    ticks = storage.ticks_for_day(source, tokyo_date)
    return audit_mod.build_session_audit(session, ticks, reveal=bool(reveal))


# --------------------------------------------------------------------------- #
# feature 2: variant lab
# --------------------------------------------------------------------------- #
@app.get("/api/variant/options")
def api_variant_options() -> dict[str, Any]:
    return {
        "defaults": variants_mod.DEFAULT_TOGGLES,
        "options": variants_mod.OPTIONS,
        "labels": {k: {str(kk): vv for kk, vv in v.items()} for k, v in variants_mod.LABELS.items()},
        "note": "A variant is the same backtester with an extra condition. The original rule is never changed.",
    }


@app.post("/api/variant")
async def api_variant(request: Request) -> dict[str, Any]:
    payload = await request.json()
    toggles = payload.get("toggles") or {}
    try:
        norm = variants_mod.normalise(toggles)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    run, candles, meta = _run_and_candles(payload.get("run_id"))
    settings = run.get("settings") or storage.get_settings()
    base = run.get("summary") or {}
    result = backtest_mod.run_backtest(candles, meta, settings, label=run.get("label", ""),
                                       variant=norm)
    return {
        "run_id": run["run_id"],
        "label": "variant, not a discovery",
        "toggles": norm,
        "described": variants_mod.describe(norm),
        "is_default": variants_mod.is_default(norm),
        "base": base,
        "variant": result["summary"],
        "delta": {
            "net_pl": (result["summary"]["total_net_pl"] or 0) - (base.get("total_net_pl") or 0),
            "trades": result["summary"]["trades"] - (base.get("trades") or 0),
            "win_rate_pct": (result["summary"]["win_rate_pct"] or 0) - (base.get("win_rate_pct") or 0),
            "max_drawdown": (result["summary"]["max_drawdown"] or 0) - (base.get("max_drawdown") or 0),
        },
        "look_ahead": result["variant"]["look_ahead"],
        "skipped_by_variant": result["variant"]["skipped_by_variant"],
        "note": (
            "This is a variant run on the same candles with the same costs, not a discovery. "
            "The default strategy was not changed."
        ),
    }


# --------------------------------------------------------------------------- #
# feature 4: cost sweep and breakeven
# --------------------------------------------------------------------------- #
@app.post("/api/costs")
async def api_costs(request: Request) -> dict[str, Any]:
    payload = await request.json()
    run, candles, meta = _run_and_candles(payload.get("run_id"))
    settings = dict(run.get("settings") or storage.get_settings())
    if payload.get("spread_pips") is not None:
        try:
            settings["spread_pips"] = float(payload["spread_pips"])
        except (TypeError, ValueError):
            raise HTTPException(400, "spread_pips must be a number")
    if payload.get("slippage_pips") is not None:
        try:
            settings["slippage_pips"] = float(payload["slippage_pips"])
        except (TypeError, ValueError):
            raise HTTPException(400, "slippage_pips must be a number")
    if not (0 <= settings["spread_pips"] <= 50) or not (0 <= settings["slippage_pips"] <= 50):
        raise HTTPException(400, "spread and slippage must be between 0 and 50 pips")
    sweep = costs_mod.sweep(candles, meta, settings,
                            slippage_pips=settings["slippage_pips"],
                            max_spread=float(payload.get("max_spread", 5.0)))
    sweep["applied"] = {"spread_pips": settings["spread_pips"],
                        "slippage_pips": settings["slippage_pips"]}
    return sweep


# --------------------------------------------------------------------------- #
# feature 7: real history download + quality score
# --------------------------------------------------------------------------- #
_download_jobs: dict[str, dict[str, Any]] = {}
_download_lock = threading.Lock()


def _download_worker(job_id: str, params: dict[str, Any]) -> None:
    def progress(p: dict[str, Any]) -> None:
        with _download_lock:
            job = _download_jobs[job_id]
            job.update({"message": p.get("message", ""), "bars": p.get("bars", 0),
                        "windows": p.get("windows", 0)})

    try:
        result = history_mod.download(
            ENV.td_api_key, symbol=params.get("symbol", ENV.td_symbol),
            interval=params.get("interval", "5min"), start=params["start"], end=params["end"],
            window_days=int(params.get("window_days", 14)), sleep_seconds=float(params.get("sleep", 8.0)),
            progress=progress)
        name = params.get("name") or history_mod.default_filename(
            result["symbol"], result["interval"], result["start"], result["end"])
        path = history_mod.write_csv(history_mod.HISTORY_DIR / name, result)
        with _download_lock:
            _download_jobs[job_id].update({
                "state": "done", "bars": result["bars"], "file": path.name,
                "message": f"saved {result['bars']} bars to data/history/{path.name}",
            })
    except Exception as exc:  # provider or validation error - shown to the user as-is
        with _download_lock:
            _download_jobs[job_id].update({"state": "error", "error": str(exc), "message": str(exc)})


@app.post("/api/history/download")
async def api_history_download(request: Request) -> dict[str, Any]:
    payload = await request.json()
    start, end = payload.get("start"), payload.get("end")
    if not start or not end:
        raise HTTPException(400, "start and end dates are required (YYYY-MM-DD)")
    try:
        datetime.strptime(start, "%Y-%m-%d")
        datetime.strptime(end, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "dates must be YYYY-MM-DD")
    if not ENV.td_api_key:
        raise HTTPException(
            400,
            "No Twelve Data API key is configured (TWELVEDATA_API_KEY in .env). "
            "Add a key and restart the app; nothing is downloaded or invented without one.",
        )
    job_id = str(uuid.uuid4())
    with _download_lock:
        _download_jobs[job_id] = {"state": "running", "message": "starting", "bars": 0,
                                  "windows": 0, "start": start, "end": end}
    threading.Thread(target=_download_worker, args=(job_id, {
        "start": start, "end": end, "interval": payload.get("interval", "5min"),
        "name": payload.get("name"),
    }), daemon=True).start()
    return {"job_id": job_id, "state": "running"}


@app.get("/api/history/download/{job_id}")
def api_history_download_status(job_id: str) -> dict[str, Any]:
    with _download_lock:
        job = _download_jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Unknown download job.")
    return job


@app.get("/api/history/files")
def api_history_files() -> dict[str, Any]:
    return {"files": history_mod.list_history_files()}


def _history_file_path(name: str) -> Path:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(400, "invalid file name")
    path = history_mod.HISTORY_DIR / name
    if not path.exists():
        raise HTTPException(404, f"data/history/{name} does not exist.")
    return path


@app.get("/api/history/quality")
def api_history_quality(file: str = Query(...), tz: str = Query("UTC")) -> dict[str, Any]:
    path = _history_file_path(file)
    try:
        candles, meta = load_candles(str(path), tz)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    report = quality_mod.score_days(candles, float(meta.get("interval_seconds") or 300))
    report["file"] = file
    report["dataset"] = meta
    return report


@app.get("/api/quality/backtest")
def api_quality_backtest(run_id: str | None = None) -> dict[str, Any]:
    run, candles, meta = _run_and_candles(run_id)
    report = quality_mod.score_days(candles, float(meta.get("interval_seconds") or 300))
    report["run_id"] = run["run_id"]
    report["label"] = run.get("label")
    report["used"] = run.get("data_quality")
    return report


# --------------------------------------------------------------------------- #
# feature 8: seasonality heatmap
# --------------------------------------------------------------------------- #
@app.get("/api/seasonality")
def api_seasonality(run_id: str | None = None) -> dict[str, Any]:
    run, candles, meta = _run_and_candles(run_id)
    try:
        data = seasonality_mod.build_seasonality(candles, float(meta.get("interval_seconds") or 300))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    data["run_id"] = run["run_id"]
    data["label_text"] = run.get("label")
    return data


# --------------------------------------------------------------------------- #
# feature 9: tick-tape rewind
# --------------------------------------------------------------------------- #
@app.get("/api/rewind/days")
def api_rewind_days() -> dict[str, Any]:
    days = storage.tick_days()
    for d in days:
        session = storage.get_session(d["mode"], d["tokyo_date"])
        d["has_session"] = session is not None
        d["state"] = (session or {}).get("state")
    return {"days": days}


@app.get("/api/rewind/{mode}/{tokyo_date}")
def api_rewind(mode: str, tokyo_date: str) -> dict[str, Any]:
    if mode not in ("live", "replay"):
        raise HTTPException(400, "mode must be live or replay")
    ticks = storage.ticks_for_day(mode, tokyo_date)
    session = storage.get_session(mode, tokyo_date)
    if not ticks and not session:
        raise HTTPException(404, "No recorded tape or session for that day.")
    return rewind_mod.build_rewind(mode, tokyo_date, ticks, session)


# --------------------------------------------------------------------------- #
# feature 10: one-page report card (HTML, print-ready)
# --------------------------------------------------------------------------- #
@app.get("/report-card/session/{mode}/{tokyo_date}", response_class=HTMLResponse)
def report_card_session(mode: str, tokyo_date: str) -> HTMLResponse:
    if mode not in ("live", "replay"):
        raise HTTPException(400, "mode must be live or replay")
    session = storage.get_session(mode, tokyo_date)
    if not session:
        raise HTTPException(404, "No such session.")
    return HTMLResponse(reportcard_mod.build_session_card(session))


@app.get("/report-card/analysis", response_class=HTMLResponse)
def report_card_analysis() -> HTMLResponse:
    live = storage.list_sessions(mode="live", limit=5000)
    replay = storage.list_sessions(mode="replay", limit=5000)
    bt = storage.latest_backtest()
    today = cal.tokyo_now(MARKET.clock()).date().isoformat()
    analysis = analysis_mod.build_analysis(live, replay, bt, today=today)
    completed = [s for s in live if s.get("state") == "SESSION_COMPLETED"]
    return HTMLResponse(reportcard_mod.build_analysis_card(analysis, completed, bt))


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
