#!/usr/bin/env bash
# Applies the combined idempotent schema (appointments, call_history, accounts, workspaces).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE=(docker compose -f "$ROOT/docker-compose.yml")

"${COMPOSE[@]}" up -d db

until "${COMPOSE[@]}" exec -T db pg_isready -U receptionist -d receptionist >/dev/null 2>&1; do
  sleep 1
done

"${COMPOSE[@]}" exec -T db psql -v ON_ERROR_STOP=1 -U receptionist -d receptionist < "$ROOT/db/supabase_schema.sql"
