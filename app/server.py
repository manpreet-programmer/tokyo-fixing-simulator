"""FastAPI server for Tokyo Fixing Sim."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import __version__
from app.accounting import summarize_trades_metrics
from app.analysis import analyze_sessions
from app.audit import build_blindfold_audit, list_auditable_dates
from app.backtest import run_backtest
from app.config import (
    HISTORY_DIR,
    SAMPLE_CSV_PATH,
    SETTINGS_RULES,
    STATIC_DIR,
    UTC,
    load_config,
)
from app.csvdata import Dataset, load_csv_file, parse_csv_text
from app.engine import TradingEngine, build_now_strip
from app.history_download import fetch_twelvedata_history
from app.market import MarketFeed, create_feed
from app.report import render_report_card_html
from app.rewind import replay_tick_tape
from app.seasonality import compute_seasonality
from app.storage import Storage
from app.variants import AVAILABLE_VARIANTS, run_variant_comparison

log = logging.getLogger(__name__)


class AppRuntime:
    """Holds live application singletons."""

    def __init__(self) -> None:
        self.cfg = load_config()
        self.storage = Storage(self.cfg.db_path)
        self.feed: MarketFeed = create_feed(self.cfg)
        self.engine = TradingEngine(
            storage=self.storage,
            mode=self.cfg.book_mode,
            stale_threshold_s=self.cfg.stale_threshold_s,
            entry_grace_s=self.cfg.entry_grace_s,
            holidays_path=self.cfg.holidays_path,
            record_ticks=True,
        )
        self.ws_clients: dict[WebSocket, str] = {}
        self.active_dataset: Dataset | None = None
        self.last_backtest: dict | None = None
        self._event_seq: int = 0
        self._event_log: deque[dict[str, Any]] = deque(maxlen=40)
        self._loop_task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None

    def _drain_engine_events(self) -> None:
        for evt in self.engine.pop_events():
            self._event_seq += 1
            evt_with_id = dict(evt)
            evt_with_id["seq"] = self._event_seq
            self._event_log.append(evt_with_id)

    def ensure_sample_dataset(self) -> Dataset | None:
        if self.active_dataset is not None:
            return self.active_dataset
        if SAMPLE_CSV_PATH.exists():
            self.active_dataset = load_csv_file(SAMPLE_CSV_PATH, input_tz_name="UTC")
        return self.active_dataset

    def build_state_payload(self, tz_choice: str = "IST") -> dict:
        now_utc = self.feed.current_time()
        quote = self.feed.get_quote()
        q_status = quote.to_status_dict(now_utc, self.cfg.stale_threshold_s)
        settings = self.storage.get_settings()
        mode = self.cfg.book_mode
        sessions = self.storage.list_sessions(mode=mode)
        metrics = summarize_trades_metrics(sessions, settings["starting_balance"])
        today_sess = self.engine.current_session
        now_strip = build_now_strip(
            now_utc=now_utc,
            state=self.engine.current_state,
            quote_status=q_status,
            holidays_path=self.cfg.holidays_path,
            tz_choice=tz_choice,
        )
        self._drain_engine_events()
        # Backtest summary for "Since you last looked" / empty-state awareness
        all_sessions = self.storage.list_sessions()
        latest_update = max(
            (s.get("updated_at", "") for s in all_sessions), default=""
        )
        return {
            "version": __version__,
            "mode": mode,
            "data_source": self.cfg.data_source,
            "now_utc": now_utc.isoformat(),
            "engine_state": self.engine.current_state,
            "quote": q_status,
            "now_strip": now_strip,
            "today_session": today_sess,
            "account": {
                "starting_balance": settings["starting_balance"],
                "balance": metrics["ending_balance"],
                "today_net_pl": float(today_sess.get("net_pl", 0.0)) if today_sess else 0.0,
                "today_gross_pl": float(today_sess.get("gross_pl", 0.0)) if today_sess else 0.0,
                "today_costs": float(today_sess.get("costs", 0.0)) if today_sess else 0.0,
                "total_net_pl": metrics["total_net_pl"],
                "total_return_pct": metrics["total_return_pct"],
                "completed_sessions": metrics["completed_sessions"],
                "skipped_sessions": metrics["skipped_sessions"],
            },
            "settings": settings,
            "has_api_key": bool(self.cfg.twelvedata_api_key),
            "events": list(self._event_log),
            "latest_session_update": latest_update,
            "active_dataset_label": (
                self.active_dataset.label if self.active_dataset else None
            ),
            "active_dataset_is_synthetic": (
                self.active_dataset.is_synthetic if self.active_dataset else None
            ),
        }

    async def broadcast_state(self) -> None:
        if not self.ws_clients:
            return
        cache: dict[str, dict] = {}
        dead: list[WebSocket] = []
        for ws, tz_choice in list(self.ws_clients.items()):
            try:
                if tz_choice not in cache:
                    cache[tz_choice] = self.build_state_payload(tz_choice=tz_choice)
                await ws.send_json(cache[tz_choice])
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.pop(ws, None)

    async def _engine_loop(self) -> None:
        assert self._stop_event is not None
        tick_count = 0
        while not self._stop_event.is_set():
            try:
                now_utc = self.feed.current_time()
                quote = self.feed.get_quote()
                self.engine.step(now_utc, quote)
                has_new = bool(self.engine.last_events)
                self._drain_engine_events()
                tick_count += 1
                # Broadcast twice a second during replay/events, once per second otherwise
                if self.ws_clients and (
                    self.cfg.data_source == "replay"
                    or has_new
                    or tick_count % 2 == 0
                ):
                    await self.broadcast_state()
            except Exception:
                log.exception("Engine step error")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                continue

    async def startup(self) -> None:
        self._stop_event = asyncio.Event()
        await self.feed.start()
        self.ensure_sample_dataset()
        # Run one immediate step so state is populated before first request
        now_utc = self.feed.current_time()
        self.engine.step(now_utc, self.feed.get_quote())
        self._loop_task = asyncio.create_task(self._engine_loop())

    async def shutdown(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
        await self.feed.stop()
        self.storage.close()


runtime = AppRuntime()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await runtime.startup()
    try:
        yield
    finally:
        await runtime.shutdown()


app = FastAPI(title="Tokyo Fixing Sim", version=__version__, lifespan=lifespan)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ── Models ───────────────────────────────────────────────────────────────────


class RepriceRequest(BaseModel):
    spread_pips: float
    slippage_pips: float
    commission: float | None = None


class NoteRequest(BaseModel):
    text: str


class VariantRequest(BaseModel):
    filter_prior_up: bool = False
    skip_t2_if_t1_stopped: bool = False
    t1_exit_1000: bool = False
    stop_03: bool = False


class ClearRequest(BaseModel):
    mode: str = "all"


class HistoryFetchRequest(BaseModel):
    days: int = 30
    load_into_backtest: bool = True


# ── Static entry & health ────────────────────────────────────────────────────


@app.get("/")
def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "version": __version__,
        "mode": runtime.cfg.book_mode,
        "data_source": runtime.cfg.data_source,
        "has_api_key": bool(runtime.cfg.twelvedata_api_key),
    }


@app.get("/api/state")
def get_state(tz: str = Query("IST")) -> dict:
    return runtime.build_state_payload(tz_choice=tz)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket, tz: str = Query("IST")) -> None:
    await ws.accept()
    tz_clean = tz.upper() if tz.upper() in ("TOKYO", "JST", "IST", "UTC") else "IST"
    runtime.ws_clients[ws] = tz_clean
    try:
        await ws.send_json(runtime.build_state_payload(tz_choice=tz_clean))
        while True:
            msg = await ws.receive_text()
            try:
                parsed = json.loads(msg)
                if isinstance(parsed, dict) and isinstance(parsed.get("tz"), str):
                    cand = parsed["tz"].upper()
                    if cand in ("TOKYO", "JST", "IST", "UTC"):
                        runtime.ws_clients[ws] = cand
                        await ws.send_json(runtime.build_state_payload(tz_choice=cand))
            except ValueError:
                pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        runtime.ws_clients.pop(ws, None)


# ── Settings ─────────────────────────────────────────────────────────────────


@app.get("/api/settings")
def get_settings() -> dict:
    rules = {
        k: {"min": v[0], "max": v[1], "label": v[2]}
        for k, v in SETTINGS_RULES.items()
    }
    return {"settings": runtime.storage.get_settings(), "rules": rules}


@app.post("/api/settings")
async def post_settings(payload: dict[str, Any]) -> dict:
    try:
        updated = runtime.storage.update_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await runtime.broadcast_state()
    return {"settings": updated}


# ── Sessions & CSV export & Journal & Report Card ────────────────────────────


@app.get("/api/sessions")
def get_sessions(mode: str = Query("all")) -> dict:
    sessions = runtime.storage.list_sessions(mode=None if mode == "all" else mode)
    notes = runtime.storage.get_all_notes()
    for s in sessions:
        n = notes.get(s["tokyo_date"])
        s["note"] = n["text"] if n else ""
        s["note_updated_at"] = n["updated_at"] if n else None
    return {"sessions": sessions, "mode": mode}


@app.get("/api/sessions.csv")
def get_sessions_csv(mode: str = Query("all")) -> Response:
    sessions = runtime.storage.list_sessions(mode=None if mode == "all" else mode)
    notes = runtime.storage.get_all_notes()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "mode",
            "tokyo_date",
            "state",
            "is_synthetic",
            "balance_before_usd",
            "balance_after_usd",
            "gross_pl_usd",
            "costs_usd",
            "net_pl_usd",
            "t1_status",
            "t1_entry_mid",
            "t1_exit_mid",
            "t1_net_pl_usd",
            "t1_exit_reason",
            "t2_status",
            "t2_entry_mid",
            "t2_exit_mid",
            "t2_net_pl_usd",
            "t2_exit_reason",
            "skip_reason",
            "note",
        ]
    )
    for s in sessions:
        trades = s.get("trades", [])
        t1 = trades[0] if len(trades) > 0 else {}
        t2 = trades[1] if len(trades) > 1 else {}
        note = notes.get(s["tokyo_date"], {}).get("text", "")
        writer.writerow(
            [
                s.get("id", ""),
                s.get("mode", ""),
                s.get("tokyo_date", ""),
                s.get("state", ""),
                s.get("is_synthetic", False),
                f"{float(s.get('balance_before', 0)):.2f}",
                f"{float(s.get('balance_after', 0)):.2f}",
                f"{float(s.get('gross_pl', 0)):.4f}",
                f"{float(s.get('costs', 0)):.4f}",
                f"{float(s.get('net_pl', 0)):.4f}",
                t1.get("status", ""),
                t1.get("entry_mid", ""),
                t1.get("exit_mid", ""),
                t1.get("net_pl", ""),
                t1.get("exit_reason", ""),
                t2.get("status", ""),
                t2.get("entry_mid", ""),
                t2.get("exit_mid", ""),
                t2.get("net_pl", ""),
                t2.get("exit_reason", ""),
                s.get("skip_reason", ""),
                note,
            ]
        )
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="tokyo_fixing_sessions.csv"'},
    )


@app.post("/api/sessions/clear")
def clear_sessions(req: ClearRequest | None = None) -> dict:
    mode = req.mode if req else "all"
    try:
        removed = runtime.storage.clear_sessions(mode=mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if mode in ("all", runtime.cfg.book_mode):
        runtime.engine.current_session = None
    return {"removed": removed, "mode": mode}


@app.get("/api/sessions/{session_id}/report", response_class=HTMLResponse)
def get_session_report_card(session_id: int) -> HTMLResponse:
    sess = runtime.storage.get_session_by_id(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found.")
    note_row = runtime.storage.get_note(sess["tokyo_date"])
    html_doc = render_report_card_html(
        sess,
        runtime.storage.get_settings(),
        note_text=note_row["text"] if note_row else "",
    )
    return HTMLResponse(content=html_doc)


@app.post("/api/notes/{tokyo_date}")
def save_note(tokyo_date: str, req: NoteRequest) -> dict:
    return runtime.storage.set_note(tokyo_date, req.text)


# ── Backtest ─────────────────────────────────────────────────────────────────


def _persist_backtest(result: dict) -> dict:
    runtime.last_backtest = result
    runtime.storage.replace_backtest_sessions(result["sessions"])
    run_meta = runtime.storage.save_backtest_run(result["label"], result)
    result["run_id"] = run_meta["id"]
    result["run_created_at"] = run_meta["created_at"]
    return result


@app.post("/api/backtest/sample")
def post_backtest_sample() -> dict:
    if not SAMPLE_CSV_PATH.exists():
        raise HTTPException(
            status_code=404,
            detail="Bundled sample CSV is missing. Run python scripts/make_synthetic_sample.py first.",
        )
    ds = load_csv_file(SAMPLE_CSV_PATH, input_tz_name="UTC")
    runtime.active_dataset = ds
    settings = runtime.storage.get_settings()
    res = run_backtest(ds, settings, holidays_path=runtime.cfg.holidays_path)
    return _persist_backtest(res)


@app.post("/api/backtest")
async def post_backtest_upload(
    file: UploadFile = File(...),
    input_tz: str = Form("UTC"),
    label: str = Form(""),
) -> dict:
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("latin-1")
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail="Could not decode CSV file as UTF-8 text."
            ) from exc
    try:
        ds = parse_csv_text(
            text=text,
            source_name=file.filename or "uploaded.csv",
            input_tz_name=input_tz or "UTC",
            explicit_label=label.strip() or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    runtime.active_dataset = ds
    settings = runtime.storage.get_settings()
    res = run_backtest(ds, settings, holidays_path=runtime.cfg.holidays_path)
    return _persist_backtest(res)


@app.get("/api/backtest/latest")
def get_latest_backtest() -> dict:
    if runtime.last_backtest is not None:
        return {"backtest": runtime.last_backtest}
    stored = runtime.storage.get_latest_backtest_run()
    if stored is not None:
        runtime.last_backtest = stored
        return {"backtest": stored}
    return {"backtest": None}


@app.post("/api/backtest/reprice")
def post_backtest_reprice(req: RepriceRequest) -> dict:
    ds = runtime.ensure_sample_dataset()
    if ds is None:
        raise HTTPException(
            status_code=400,
            detail="No dataset loaded. Upload a CSV or run the bundled sample backtest first.",
        )
    if req.spread_pips < 0 or req.spread_pips > 50:
        raise HTTPException(status_code=400, detail="Spread must be between 0 and 50 pips.")
    if req.slippage_pips < 0 or req.slippage_pips > 50:
        raise HTTPException(status_code=400, detail="Slippage must be between 0 and 50 pips.")
    settings = runtime.storage.get_settings()
    settings["spread_pips"] = req.spread_pips
    settings["slippage_pips"] = req.slippage_pips
    if req.commission is not None:
        if req.commission < 0 or req.commission > 500:
            raise HTTPException(status_code=400, detail="Commission must be between $0 and $500.")
        settings["commission"] = req.commission
    return run_backtest(
        ds,
        settings,
        holidays_path=runtime.cfg.holidays_path,
        include_analysis=False,
        include_baselines=False,
    )


@app.get("/api/backtest/runs")
def list_backtest_runs() -> dict:
    return {"runs": runtime.storage.list_backtest_runs()}


# ── Analysis ─────────────────────────────────────────────────────────────────


@app.get("/api/analysis")
def get_analysis(mode: str = Query("backtest")) -> dict:
    settings = runtime.storage.get_settings()
    if mode == "backtest":
        bt = runtime.last_backtest or runtime.storage.get_latest_backtest_run()
        if bt is not None:
            return {
                "mode": "backtest",
                "analysis": analyze_sessions(
                    bt.get("sessions", []),
                    starting_balance=float(
                        bt.get("settings_used", {}).get(
                            "starting_balance", settings["starting_balance"]
                        )
                    ),
                    source_label=bt.get("label", "Backtest"),
                    is_synthetic=bool(bt.get("is_synthetic", False)),
                ),
            }
    sessions = runtime.storage.list_sessions(mode=None if mode == "all" else mode)
    is_synth = mode == "replay" or any(bool(s.get("is_synthetic")) for s in sessions)
    label = {
        "live": "Live simulation book",
        "replay": "Replay book (synthetic / offline)",
        "backtest": "Backtest book",
        "all": "All books combined",
    }.get(mode, mode)
    return {
        "mode": mode,
        "analysis": analyze_sessions(
            sessions,
            starting_balance=settings["starting_balance"],
            source_label=label,
            is_synthetic=is_synth,
        ),
    }


# ── Lab: Audit / Variants / Seasonality / Rewind ─────────────────────────────


@app.get("/api/lab/audit/dates")
def get_audit_dates() -> dict:
    ds = runtime.ensure_sample_dataset()
    if ds is None:
        return {"dates": [], "dataset_label": None}
    return {
        "dataset_label": ds.label,
        "is_synthetic": ds.is_synthetic,
        "dates": list_auditable_dates(ds),
    }


@app.get("/api/lab/audit")
def get_audit(date: str = Query(...), reveal: bool = Query(False)) -> dict:
    ds = runtime.ensure_sample_dataset()
    if ds is None:
        raise HTTPException(
            status_code=400,
            detail="No dataset loaded. Run the bundled sample backtest or upload a CSV first.",
        )
    try:
        return build_blindfold_audit(
            dataset=ds,
            tokyo_date_str=date,
            settings=runtime.storage.get_settings(),
            reveal=reveal,
            holidays_path=runtime.cfg.holidays_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/lab/variants/options")
def get_variant_options() -> dict:
    return {"options": AVAILABLE_VARIANTS}


@app.post("/api/lab/variants")
def post_variants(req: VariantRequest) -> dict:
    ds = runtime.ensure_sample_dataset()
    if ds is None:
        raise HTTPException(
            status_code=400,
            detail="No dataset loaded. Run the bundled sample backtest or upload a CSV first.",
        )
    return run_variant_comparison(
        dataset=ds,
        settings=runtime.storage.get_settings(),
        options=req.model_dump(),
        holidays_path=runtime.cfg.holidays_path,
    )


@app.get("/api/lab/seasonality")
def get_seasonality() -> dict:
    ds = runtime.ensure_sample_dataset()
    if ds is None:
        raise HTTPException(
            status_code=400,
            detail="No dataset loaded. Run the bundled sample backtest or upload a CSV first.",
        )
    return compute_seasonality(ds)


@app.get("/api/lab/rewind/dates")
def get_rewind_dates() -> dict:
    return {"dates": runtime.storage.list_tick_dates()}


@app.get("/api/lab/rewind/{tokyo_date}")
def get_rewind_replay(tokyo_date: str) -> dict:
    ticks = runtime.storage.get_ticks(tokyo_date)
    if not ticks:
        raise HTTPException(
            status_code=404,
            detail=f"No recorded ticks stored for {tokyo_date}. Ticks are captured during 09:20–10:40 JST in live or replay mode.",
        )
    # Match balance_before from stored session if one exists
    stored_sess = runtime.storage.get_session("live", tokyo_date) or runtime.storage.get_session(
        "replay", tokyo_date
    )
    bal_before = float(stored_sess["balance_before"]) if stored_sess else None
    mode = stored_sess["mode"] if stored_sess else "replay"
    try:
        return replay_tick_tape(
            ticks=ticks,
            settings=runtime.storage.get_settings(),
            balance_before=bal_before,
            stale_threshold_s=runtime.cfg.stale_threshold_s,
            entry_grace_s=runtime.cfg.entry_grace_s,
            holidays_path=runtime.cfg.holidays_path,
            mode=mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── Real history download (Twelve Data) ──────────────────────────────────────


@app.post("/api/history/fetch")
def post_history_fetch(req: HistoryFetchRequest) -> dict:
    if not runtime.cfg.twelvedata_api_key:
        raise HTTPException(
            status_code=400,
            detail="Market data unavailable — add TWELVEDATA_API_KEY to .env and restart to download real history.",
        )
    try:
        res = fetch_twelvedata_history(
            api_key=runtime.cfg.twelvedata_api_key,
            days=req.days,
            output_path=HISTORY_DIR / "usdjpy_5m_twelvedata.csv",
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if req.load_into_backtest:
        ds = load_csv_file(Path(res["file_path"]), input_tz_name="UTC")
        runtime.active_dataset = ds
        bt = run_backtest(ds, runtime.storage.get_settings(), holidays_path=runtime.cfg.holidays_path)
        res["backtest_run_id"] = _persist_backtest(bt)["run_id"]
    return res


# ── Backup / Restore full SQLite DB as JSON ──────────────────────────────────


@app.get("/api/backup")
def get_backup() -> JSONResponse:
    data = runtime.storage.export_backup()
    return JSONResponse(
        content=data,
        headers={
            "Content-Disposition": 'attachment; filename="tokyo_fixing_backup.json"'
        },
    )


@app.post("/api/restore")
async def post_restore(file: UploadFile = File(...)) -> dict:
    raw = await file.read()
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Backup file is not valid JSON. Export a fresh backup from Settings and try again.",
        ) from exc
    try:
        result = runtime.storage.restore_backup(data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"restored": result}
