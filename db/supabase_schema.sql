-- Combined Supabase / PostgreSQL schema for Universal AI Voice Receptionist.
-- Paste this into Supabase SQL Editor (or apply to local Docker Postgres).
-- Safe to run multiple times (idempotent).

CREATE EXTENSION IF NOT EXISTS btree_gist;

-- 1. Appointments table with atomic overlap prevention (no double-booking).
CREATE TABLE IF NOT EXISTS appointments (
    id BIGSERIAL PRIMARY KEY,
    business_id TEXT NOT NULL,
    service TEXT NOT NULL,
    start_ts TIMESTAMPTZ NOT NULL,
    end_ts TIMESTAMPTZ NOT NULL,
    customer_name TEXT NOT NULL,
    customer_phone TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'booked' CHECK (status IN ('booked', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT appointments_positive_duration CHECK (end_ts > start_ts)
);

CREATE INDEX IF NOT EXISTS appointments_business_start_idx
    ON appointments (business_id, start_ts);

ALTER TABLE appointments
    DROP CONSTRAINT IF EXISTS appointments_no_booked_overlap;

ALTER TABLE appointments
    ADD CONSTRAINT appointments_no_booked_overlap
    EXCLUDE USING gist (
        business_id WITH =,
        tstzrange(start_ts, end_ts, '[)') WITH &&
    ) WHERE (status = 'booked');

ALTER TABLE appointments ADD COLUMN IF NOT EXISTS idempotency_key TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS appointments_idempotency_key_uidx
    ON appointments (business_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- 2. Call history & transcripts table.
CREATE TABLE IF NOT EXISTS call_history (
    call_id TEXT PRIMARY KEY,
    business_id TEXT NOT NULL,
    transport TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    duration_s DOUBLE PRECISION DEFAULT 0.0,
    language TEXT,
    turn_count INTEGER DEFAULT 0,
    barge_in_count INTEGER DEFAULT 0,
    avg_response_ms DOUBLE PRECISION,
    status TEXT NOT NULL DEFAULT 'completed',
    tools_used JSONB NOT NULL DEFAULT '[]'::jsonb,
    transcript JSONB NOT NULL DEFAULT '[]'::jsonb,
    handoff_summary TEXT
);

ALTER TABLE call_history ADD COLUMN IF NOT EXISTS usage JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE call_history ADD COLUMN IF NOT EXISTS usage_cost_inr DOUBLE PRECISION DEFAULT 0.0;
ALTER TABLE call_history ADD COLUMN IF NOT EXISTS turn_traces JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE call_history ADD COLUMN IF NOT EXISTS events JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE call_history ADD COLUMN IF NOT EXISTS handoff_payload JSONB;
ALTER TABLE call_history ADD COLUMN IF NOT EXISTS recording_path TEXT;

CREATE INDEX IF NOT EXISTS call_history_started_at_idx
    ON call_history (started_at DESC);

CREATE INDEX IF NOT EXISTS call_history_business_idx
    ON call_history (business_id, started_at DESC);

-- 3. User accounts for building custom receptionists & personal dashboards.
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 4. Custom business-specific voice receptionists owned by an account.
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    business_name TEXT NOT NULL,
    business_type TEXT NOT NULL,
    config_json JSONB NOT NULL,
    voice_settings JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS workspaces_owner_idx
    ON workspaces (owner_id, created_at DESC);

-- 5. Real phone numbers provisioned for a business receptionist (Twilio).
CREATE TABLE IF NOT EXISTS phone_numbers (
    id BIGSERIAL PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    e164 TEXT NOT NULL UNIQUE,
    provider TEXT NOT NULL DEFAULT 'twilio',
    provider_sid TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS phone_numbers_workspace_idx
    ON phone_numbers (workspace_id, created_at DESC);

-- 6. Voicemail messages left by callers for the team.
CREATE TABLE IF NOT EXISTS voicemails (
    id BIGSERIAL PRIMARY KEY,
    business_id TEXT NOT NULL,
    call_id TEXT,
    caller_name TEXT NOT NULL,
    caller_phone TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS voicemails_business_idx
    ON voicemails (business_id, created_at DESC);

-- 7. Named administrators with roles (owner > admin > viewer).
CREATE TABLE IF NOT EXISTS admin_users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'admin' CHECK (role IN ('owner', 'admin', 'viewer')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at TIMESTAMPTZ
);

-- 8. Named voice agents (persona presets selectable as the active agent).
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    tone TEXT NOT NULL DEFAULT '',
    extra_instructions TEXT NOT NULL DEFAULT '',
    voice TEXT NOT NULL DEFAULT '',
    pipeline TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 9. External Calendar & CRM integration sync audit log.
CREATE TABLE IF NOT EXISTS integration_sync_log (
    id BIGSERIAL PRIMARY KEY,
    appointment_id BIGINT,
    business_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    action TEXT NOT NULL,
    ok BOOLEAN NOT NULL DEFAULT FALSE,
    external_id TEXT,
    error TEXT,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS integration_sync_log_created_idx
    ON integration_sync_log (created_at DESC);
