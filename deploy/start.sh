#!/bin/sh
# Starts the demo inside the container: SupportGuard on an internal port, Orbitly on the port the host gives us.
# Everything here is invented demo data. The secret below protects nothing real (it only signs demo tickets
# between two programs that run in the same container).
set -e
PORT="${PORT:-8010}"

cd /srv/supportguard
export WEBHOOK_SECRET="orbitly-demo-only-secret"
export SUPPORTGUARD_DB="/tmp/demo-supportguard.db"
export SUPPORTGUARD_KB_DIR="/srv/orbitly/support/kb"
rm -f "$SUPPORTGUARD_DB"
python scripts/seed_db.py "$SUPPORTGUARD_DB"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8011 &

cd /srv/orbitly/backend
export ORBITLY_DEMO=1
export ORBITLY_DB="/tmp/demo.db"
export ORBITLY_BASE_URL="${RENDER_EXTERNAL_URL:-http://localhost:$PORT}"
export SUPPORTGUARD_URL="http://127.0.0.1:8011"
export SUPPORTGUARD_SECRET="orbitly-demo-only-secret"
exec python -m uvicorn orbitly.main:app --host 0.0.0.0 --port "$PORT"
