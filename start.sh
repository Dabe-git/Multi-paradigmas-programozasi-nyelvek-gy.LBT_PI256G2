#!/usr/bin/env bash
# Start the backend, the frontend and the maintenance controller (check only).
# Ctrl+C stops all three. This script never enables a database swap.
#
#   ./start.sh
#
# Backend:  http://127.0.0.1:8000  (API docs: /docs)
# Frontend: http://localhost:8501
set -euo pipefail
cd "$(dirname "$0")"

PY=venv/bin/python
if [[ ! -x "$PY" ]]; then
  echo "No venv found. Run first:"
  echo "  python3 -m venv venv && venv/bin/python -m pip install -r requirements.txt"
  exit 1
fi

RUN_DIR=.run
mkdir -p "$RUN_DIR"
PIDS=()

stop_all() {
  trap - EXIT INT TERM
  echo
  echo "Stopping..."
  for pid in "${PIDS[@]}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
  rm -f "$RUN_DIR"/*.pid
  echo "All stopped."
}
trap stop_all EXIT
trap 'exit 0' INT TERM

start() {  # start NAME COMMAND...: run in the background and remember the PID
  local name=$1
  shift
  "$@" &
  PIDS+=($!)
  echo $! >"$RUN_DIR/$name.pid"
  echo "Started $name (pid $!)"
}

if [[ ! -f local.db ]]; then
  echo "No local database yet: creating it with the seed data"
  "$PY" -m scripts.init_db
fi

start backend "$PY" -m uvicorn backend.main:app --port 8000
start frontend env API_BASE_URL=http://127.0.0.1:8000 \
  "$PY" -m streamlit run frontend/app.py --server.headless true --server.port 8501

if grep -Eq '^RENDER_API_KEY=.+' .env 2>/dev/null; then
  # check-only: no --allow-swap, so it only logs what it finds
  start controller "$PY" -m maintenance.controller run
else
  echo "Controller not started: RENDER_API_KEY is not set in .env"
fi

echo
echo "Backend:  http://127.0.0.1:8000/docs"
echo "Frontend: http://localhost:8501"
echo "Press Ctrl+C to stop everything."
wait
