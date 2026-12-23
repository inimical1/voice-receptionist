#!/usr/bin/env bash
# One-command launcher for the unified Universal AI Voice Receptionist (Admin Control Plane + LiveKit + AudioSocket).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker Desktop is not running. Start Docker Desktop first, then re-run ./scripts/start_product.sh" >&2
  exit 1
fi

# Reuse already-running Samantha containers if present, else start from compose.
if ! docker ps --format '{{.Names}}' | grep -q '^samantha-db$'; then
  docker compose up -d db livekit
fi

echo "Waiting for PostgreSQL..."
for ((i = 1; i <= 30; i++)); do
  if docker exec samantha-db pg_isready -U receptionist -d receptionist >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

echo "Applying database schema (idempotent, includes appointments, call_history, accounts, workspaces)..."
docker exec -i samantha-db psql -U receptionist -d receptionist -v ON_ERROR_STOP=1 < db/supabase_schema.sql >/dev/null

echo ""
echo "Ready!"
echo "  Caller UI (WebRTC):  http://127.0.0.1:8000"
echo "  Admin Control Plane: http://127.0.0.1:8000/admin"
echo "  AudioSocket (PBX):   0.0.0.0:9092"
echo ""
export AUDIOSOCKET_ENABLED="${AUDIOSOCKET_ENABLED:-1}"
exec .venv/bin/python -m uvicorn receptionist.server:app --reload --port 8000
