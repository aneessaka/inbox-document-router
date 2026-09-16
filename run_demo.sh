#!/usr/bin/env bash
# One command to take the whole thing from cold to proven.
#
#   ./run_demo.sh                       remittance vertical, live mode
#   ./run_demo.sh shadow                remittance vertical, shadow mode
#   VERTICAL=freight ./run_demo.sh      a different vertical, same engine
#
# Leaves the service running on :8099 — open http://127.0.0.1:8099 for the
# operations dashboard.
set -euo pipefail

cd "$(dirname "$0")"
MODE="${1:-live}"
export VERTICAL="${VERTICAL:-remittance}"
PORT="${PORT:-8099}"

echo "▸ stopping any previous instance"
pgrep -f "uvicorn app.main" | xargs -r kill 2>/dev/null || true
sleep 1

echo "▸ clearing state (sqlite db + quarantined files)"
rm -f  data/ingestion.db
rm -rf data/quarantine

echo "▸ rebuilding the $VERTICAL corpus"
python3 "corpus/$VERTICAL/generate.py"

echo "▸ starting the ingestion service on :$PORT (vertical: $VERTICAL)"
nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" \
      --log-level warning > /tmp/ingestion.log 2>&1 &
for _ in $(seq 1 30); do
  sleep 1
  curl -sf "http://127.0.0.1:$PORT/health" >/dev/null && break
done
curl -s "http://127.0.0.1:$PORT/health"; echo

python3 tests/run_corpus.py --mode "$MODE"
python3 tests/prove_reliability.py

echo "▸ dashboard: http://127.0.0.1:$PORT   (logs: /tmp/ingestion.log)"
