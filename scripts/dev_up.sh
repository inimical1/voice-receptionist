#!/usr/bin/env bash
# Idempotently starts Postgres and LiveKit via Docker Compose, waits for health, and applies schema.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

compose_cmd() {
  # Uses docker compose v2 if available, otherwise falls back to docker-compose.
  if docker compose version >/dev/null 2>&1; then
    docker compose "$@"
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose "$@"
  else
    echo "ERROR: Neither 'docker compose' nor 'docker-compose' is installed." >&2
    exit 1
  fi
}

check_docker() {
  # Verifies that the Docker daemon is running before launching services.
  if ! docker info >/dev/null 2>&1; then
    echo "ERROR: Docker is not running. Start Docker Desktop and re-run scripts/dev_up.sh." >&2
    exit 1
  fi
}

wait_for_postgres() {
  # Polls Postgres inside Docker until it reports healthy and accepts queries.
  local attempts=30
  for ((i = 1; i <= attempts; i++)); do
    if compose_cmd exec -T db pg_isready -U receptionist -d receptionist >/dev/null 2>&1; then
      echo "Postgres is ready."
      return 0
    fi
    sleep 1
  done
  echo "ERROR: Postgres did not become ready within ${attempts}s." >&2
  exit 1
}

wait_for_livekit() {
  # Polls LiveKit's HTTP endpoint on loopback until it accepts connections.
  local attempts=30
  for ((i = 1; i <= attempts; i++)); do
    if curl -s -o /dev/null --max-time 2 http://127.0.0.1:7880 >/dev/null 2>&1; then
      echo "LiveKit is ready."
      return 0
    fi
    sleep 1
  done
  echo "ERROR: LiveKit did not become ready on http://127.0.0.1:7880 within ${attempts}s." >&2
  exit 1
}

apply_schema() {
  # Applies the combined idempotent schema (appointments, call_history, accounts, workspaces).
  if [[ ! -f db/supabase_schema.sql ]]; then
    echo "ERROR: db/supabase_schema.sql not found in $ROOT_DIR." >&2
    exit 1
  fi
  compose_cmd exec -T db psql -U receptionist -d receptionist -v ON_ERROR_STOP=1 < db/supabase_schema.sql >/dev/null
  echo "Applied db/supabase_schema.sql."
}

main() {
  # Orchestrates startup, health waits, schema sync, and prints the app launch command.
  check_docker
  echo "Starting Docker services (db, livekit)..."
  compose_cmd up -d db livekit
  wait_for_postgres
  wait_for_livekit
  apply_schema
  echo ""
  echo "Services are up. Start the app server with:"
  echo "  cd \"$ROOT_DIR\" && .venv/bin/python -m uvicorn receptionist.server:app --reload --port 8000"
}

main "$@"
