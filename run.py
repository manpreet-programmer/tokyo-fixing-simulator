#!/usr/bin/env python3
"""Start the Tokyo Fixing Strategy Simulator.

    python run.py                 # http://127.0.0.1:8770
    python run.py --port 9000
    python run.py --version

Environment is read from a .env file next to this script (see .env.example).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def main() -> int:
    parser = argparse.ArgumentParser(description="Tokyo Fixing Strategy Simulator")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")

    from app.config import APP_NAME, APP_VERSION, BUILD_STAMP, DATA_DIR, DB_PATH, load_env_config

    if args.version:
        print(f"{APP_NAME} {APP_VERSION} ({BUILD_STAMP})")
        return 0

    cfg = load_env_config()
    if args.port:
        cfg.port = args.port
    if args.host:
        cfg.host = args.host

    import uvicorn

    print("=" * 72)
    print(f"{APP_NAME}  {BUILD_STAMP}")
    print("-" * 72)
    print(f"Dashboard        : http://{cfg.host}:{cfg.port}")
    print(f"Data source      : {cfg.data_source}")
    if cfg.data_source == "twelvedata":
        print(f"Provider         : Twelve Data ({cfg.td_symbol}) via {cfg.td_transport}")
        print(f"API key          : {'set' if cfg.td_api_key else 'MISSING - no prices will appear'}")
    elif cfg.data_source == "replay":
        print(f"Replay file      : {cfg.replay_file or 'not set'}")
        print(f"Replay speed     : {cfg.replay_speed}x (virtual seconds per real second)")
    print(f"Storage          : {DB_PATH}")
    print(f"Holiday list     : {DATA_DIR / 'holidays.txt'}")
    print("-" * 72)
    print("Virtual trading only. No brokerage connection, no real orders.")
    if cfg.data_source == "twelvedata" and not cfg.td_api_key:
        print("Set TWELVEDATA_API_KEY in .env to receive live USD/JPY prices.")
    print("=" * 72)

    uvicorn.run("app.server:app", host=cfg.host, port=cfg.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
