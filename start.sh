#!/usr/bin/env bash
set -euo pipefail

echo "[creatorops] Running database migrations..."
(cd /app/backend && alembic upgrade head)

echo "[creatorops] Starting FastAPI backend on 127.0.0.1:8000..."
(cd /app/backend && exec uvicorn app.api.main:app --host 127.0.0.1 --port 8000 --workers 1) &
API_PID=$!

# Wait until FastAPI responds before opening Next.js traffic.
python3 - <<'PY'
import sys, time, urllib.request
for _ in range(40):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=1) as r:
            if r.status == 200:
                sys.exit(0)
    except Exception:
        time.sleep(0.5)
print("[creatorops] Backend did not become healthy in time", file=sys.stderr)
sys.exit(1)
PY

echo "[creatorops] Starting Next.js frontend on 0.0.0.0:${PORT:-10000}..."
(cd /app/frontend && exec env PORT="${PORT:-10000}" HOSTNAME="0.0.0.0" node server.js) &
WEB_PID=$!

cleanup() {
  kill "$API_PID" "$WEB_PID" 2>/dev/null || true
}
trap cleanup SIGTERM SIGINT

# Exit if either process dies so Render restarts the container.
wait -n "$API_PID" "$WEB_PID"
EXIT_CODE=$?
cleanup
wait || true
exit "$EXIT_CODE"
