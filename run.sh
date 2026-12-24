#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "Creating virtual environment in .venv..."
  python3 -m venv .venv
fi

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp .env.example .env
  echo "Created .env from .env.example. Add TWELVEDATA_API_KEY in .env for live USD/JPY quotes."
fi

echo "Installing dependencies..."
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt

if [ ! -f "sample_data/SYNTHETIC_usdjpy_5m_sample.csv" ]; then
  echo "Generating synthetic sample CSV..."
  .venv/bin/python scripts/make_synthetic_sample.py
fi

echo "Starting Tokyo Fixing Sim at http://127.0.0.1:8770"
exec .venv/bin/python run.py
