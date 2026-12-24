#!/usr/bin/env bash
# Start the simulator. First run creates a virtual environment and installs
# the four dependencies.
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if [ ! -d .venv ]; then
  echo "Creating virtual environment in .venv ..."
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
. .venv/bin/activate
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

if [ ! -f .env ]; then
  echo "No .env found - copying .env.example (edit it to add your API key)."
  cp .env.example .env
fi

exec python run.py "$@"
