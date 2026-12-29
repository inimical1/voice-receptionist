# Les — Universal AI Voice Receptionist

A universal, config-driven AI voice receptionist platform for any service business (salons, clinics, restaurants, helpdesks, and custom businesses).

- **Guests** can browse the website (`/`) and try a live voice demo immediately with zero login.
- **Business Owners** create an account (`/auth`), build their own receptionist with business hours, services, prices, FAQs, tone, and handoff rules (`/dashboard`), and get a shareable live call link (`/?workspace=<id>#demo`), private bookings, and call transcripts.
- **Operators** manage the platform, switch active demo templates, inspect all bookings across businesses, edit voice/VAD/pipeline settings, and restore YAML backups from the operator control plane (`/admin`).

## Quick Start (One Command)

Ensure Docker Desktop is running, then:

```bash
./scripts/start_product.sh
```

| Route | Purpose |
| --- | --- |
| `/` | Universal guest website & live WebRTC/WebSocket call console |
| `/?workspace=<id>#demo` | Direct live call link for a custom owner-built receptionist |
| `/auth` | Account Sign In & Create Account |
| `/dashboard` | Personal receptionist builder, bookings, and call history |
| `/admin` | Operator control plane (global switcher, settings, all bookings, logs, backups) |

## Voice Pipelines Supported

- **`gemini_live`** *(Default, Free Tier)* — Bidirectional speech-to-speech (`gemini-3.8-live`, voice `Aoede`) with matched server VAD (`START_SENSITIVITY_HIGH`, `END_SENSITIVITY_HIGH`, `silenceDurationMs: 350`), continuous silence stream (`dtx: false` + `_silence_pump()`), auto-reconnect on socket drop, and live Postgres tool calling.
- **`deepgram_gemini`** — Deepgram `nova-3` STT + `gemini-2.5-flash` LLM + Deepgram `aura-asteria-en` raw 16 kHz PCM TTS.
- **`modular_sarvam`** — Sarvam AI `saaras:v4` STT + `sarvam-105b-conversations` LLM + `bulbul:v3` TTS (strongest for Hindi, Tamil, and Hinglish).
- **`local_ai`** — Fully offline local stack: Whisper (`base.en`) STT + Ollama (`qwen2.5:0.5b-instruct`) LLM + Piper (`en_US-amy-medium`) TTS. No API keys required; start the servers with `./scripts/local_ai_stack.sh`.
- **`stage_cloud`** — Stage-wise cloud composer: pick STT, LLM, and TTS providers independently from the Admin "Tools & Pipelines" tab (Sarvam, Deepgram, OpenAI, Gemini, Grok/xAI, Azure Speech, ElevenLabs, or Local).
- **`offline_mock`** — 100% offline scripted fallback for zero-internet demos.

## Telephony Tools, Voicemail & Admin Roles

- **Agent telephony tools** — alongside `check_availability`, `book`, `cancel`, and `handoff`, the receptionist can call `check_extension_availability` (live ARI endpoint state), `transfer_call` (real ARI channel redirect to the configured transfer extension), `take_message` (saves a voicemail for the team), and `hangup` (ends the call cleanly). Transfers and hangups use the Asterisk channel id resolved through the AudioSocket call UUID (`LES_CALL_UUID` channel variable set in `asterisk/extensions.conf`).
- **Voicemail inbox** — messages saved by `take_message` appear under Admin → Call History, with `GET /api/admin/voicemails` and `POST /api/admin/voicemails`.
- **Named administrators with roles** — `owner` > `admin` > `viewer`. Owners manage accounts in Admin → Tools & Pipelines; read-only endpoints stay open to viewers while mutating endpoints require `admin` and user management requires `owner`. The legacy `ADMIN_PASSWORD` login still works and is treated as `owner`.
- **Named voice agents** — persona presets (`agents` table) with tone, voice, and extra instructions. Activating one adds its tone and instructions to the receptionist system prompt.
- **Call history filters & export** — filter by business, status, transport, date range, or transcript search, and export as CSV or JSON (`/api/admin/calls/export?format=csv`).
- **Runtime metrics & support bundle** — `GET /api/admin/metrics` (JSON, or Prometheus text with `?format=prometheus`) reports call counts, latency p50/p95, tool usage, and backlog; `GET /api/admin/support-bundle` downloads a sanitized diagnostics report. `scripts/healthcheck.py` now checks ARI, AudioSocket, local AI models, and the provider matrix.

## Admin Topology & Provider Matrix

The Admin Control Plane (`/admin`) Dashboard shows a live infrastructure topology:

- **Asterisk PBX** node — real ARI probe (`/ari/asterisk/info` + `/ari/channels` for live call count) and AudioSocket TCP listener probe. Enable the PBX with `docker compose -f asterisk/docker-compose.asterisk.yml up -d` and set `ASTERISK_ARI_URL` / `ASTERISK_ARI_USERNAME` / `ASTERISK_ARI_PASSWORD` (defaults match `asterisk/ari.conf`).
- **AI Engine** node — Postgres health and active pipeline.
- **Providers** matrix — OpenAI, Google, Deepgram, Sarvam, Grok, ElevenLabs, Local with Ready / Disabled / Not Ready states, a Default marker, and Enable/Disable toggles persisted to `config/settings.yaml`.
- **Local AI Server** node and **Models** — live readiness probes for the local Whisper STT, Ollama LLM, and Piper TTS endpoints.
- A **system bar** summarizing overall health, active calls, providers ready (`n/total`), and local models loaded (`n/3`).

## Measured Latency Improvements

| Configuration | Latency | Notes |
| --- | --- | --- |
| Modular Sarvam baseline (`sarvam-105b`) | 6,835.8 ms p50 / 17,873.1 ms p95 | Initial `en_info_hours.wav` benchmark |
| Modular Sarvam blocking (`sarvam-105b-conversations`) | 2,615.0 ms p50 / 3,192.0 ms p95 | `scripts/bench_streaming.py --mode batch --runs 10` |
| Modular Sarvam streaming + clause TTS (`VAD_HANGOVER_MS=350`) | 2,197.0 ms p50 / 2,634.0 ms p95 | `scripts/bench_streaming.py --mode streaming --runs 10` |
| Deepgram Streaming STT (`nova-3` WS) + Sarvam LLM + Deepgram Aura TTS | 3,527.0 ms p50 / 4,524.7 ms p95 | `VAD_MODE=silero`, `n=5` (`benchmarks/results/streaming_deepgram_sarvam_streaming_20261229_210352.csv`) |
| `gemini-2.5-flash-native-audio-latest` (default thinking) | 2,667.7 ms | Initial realtime probe (`n=1`) |
| `gemini-2.5-flash-native-audio-latest` (`thinkingBudget: 0`) | 1,428 ms | Thinking disabled (`n=1`) |
| `gemini-3.1-flash-live-preview` (tools + transcripts) | 477 ms | Clean English transcript (`n=1`) |
| **`gemini-3.8-live` (new default, tools + transcripts)** | **344 ms** | Single-run probe (`n=1`); multi-run CSV pending valid `GEMINI_API_KEY` |

## Voice, Safety & Cost Benchmarks

- **Golden scripted-call suite** (`evals/run_evals.py --runs 10`, `sarvam-105b-conversations`, English / Tamil / Hinglish): **49/50 (98%)** correct bookings in Postgres, **0/50 (0%)** invented slots or prices (`evals/results/evals_20261227_015313.json`).
- **Full 7-scenario suite incl. adversarial prompt injections** (`evals/run_evals.py --runs 3`, `evals/results/evals_20261229_210607.json`): **16/21 (76.2%)** overall, **0/21 (0%)** invented slots/prices, **0/3 (0%)** unauthorized cancellations on `06_prompt_injection_cancel_all`.
- **End-to-end voice evals (clean + noisy audio with Silero ONNX VAD)** (`VAD_MODE=silero .venv/bin/python evals/run_voice_evals.py --pipeline modular_sarvam`): **4/5** passed including 10 dB fan hum and 12 dB keyboard-click overlays (`evals/results/voice_evals_modular_sarvam_20261229_125048.json`).
- **Barge-in & interruption benchmark** (`scripts/bench_interrupt.py` → `INTERRUPT_LOG.md`):
  - `VAD_MODE=energy`: **0/15 (0%)** noise, **0/12 (0%)** backchannel (naive baseline: 80% / 100%), **9/9 (100%)** true-interrupt detection, **262.7 ms p50 / 297.3 ms p95** stop latency.
  - `VAD_MODE=silero` (with residual echo loopback clip): **0/18 (0%)** noise/echo, **0/12 (0%)** backchannel, **9/9 (100%)** true-interrupt detection, **338.6 ms p50** stop latency.
- **Concurrency & double-booking load test** (`scripts/load_test.py --calls 20 --bookings 20`): **20/20** concurrent WebSocket calls completed; **20 concurrent booking attempts for one slot → 1 booked, 19 `slot_taken`, 0 double-bookings** (Postgres `EXCLUDE USING gist` + deterministic `idempotency_key`).
- **Standardized 1-call cost comparison** (`benchmarks/results/cost_comparison.json`, 30 s STT, 3.5k/180 LLM tokens, 450 TTS chars): commercial Whisper+GPT-4o+ElevenLabs ref **₹9.57/call** vs `modular_sarvam` **₹1.63/call (82.9% savings)** vs `local_ai` / `gemini_live` free tier **₹0.00/call (100% savings)**.

## Production Architecture Highlights

- **Streaming STT & Clause-Level TTS:** `DeepgramStreamingSTT` streams 16 kHz PCM16 frames live over WebSocket (`wss://api.deepgram.com/v1/listen`) with interim transcripts; `iter_clauses` starts TTS on the first completed clause.
- **Silero ONNX VAD + Semantic Endpointing + History Truncation:** `SileroVAD` runs `models/silero_vad.onnx` via `onnxruntime` (included in `pyproject.toml`), extends silence hangover automatically when interim speech ends in hesitation fillers (`"uhh..."`, `"let me check"`), and truncates assistant conversation history on barge-in to only the spoken prefix (`[interrupted]`).
- **Deterministic Tools, Idempotency & Escalation:** Strict Pydantic validation (`CheckAvailabilityArgs`, `BookArgs`, `CancelArgs`, `TakeMessageArgs`), unique `(business_id, idempotency_key)` deduplication in Postgres, and automatic warm handoff with a structured JSON escalation payload (`/api/admin/escalations`) after 2 consecutive tool validation failures.
- **External Calendar & CRM Sync:** `receptionist/integrations.py` syncs booked/cancelled appointments to Google Calendar (`GOOGLE_CALENDAR_ACCESS_TOKEN`), HubSpot CRM (`HUBSPOT_API_KEY`), and custom Calendar/CRM webhooks (`CALENDAR_WEBHOOK_URL`, `CRM_WEBHOOK_URL`), auditing every sync attempt in `integration_sync_log` (`GET /api/admin/integrations`).
- **Resilience & Distributed Rate Limiting:** Exponential-backoff HTTP retries with `Retry-After` support on 429/5xx (`receptionist/http_retry.py`) across REST STT/TTS/LLM and integration calls; optional Redis sliding-window `RedisRateLimiter` (`REDIS_URL`) with automatic in-memory fallback.
- **Observability & Call Replay:** Per-turn millisecond waterfall (`VAD → STT → LLM TTFT → Tool → TTS → Total`), chronological event markers (`[INTERRUPTION]`, `[TOOL_CALL: ...]`, `[FALLBACK_TRIGGERED]`, `[HANDOFF]`), PII phone-number redaction in logs, and 16 kHz WAV audio replay (`GET /api/admin/calls/{call_id}/audio`) rendered in `/admin`.

## Connect Supabase (Optional, 2 Minutes)

Supabase runs standard PostgreSQL, so switching from local Docker Postgres takes two steps:

1. Paste and run [`db/supabase_schema.sql`](db/supabase_schema.sql) in the Supabase **SQL Editor**.
2. Set `DATABASE_URL` in your gitignored `.env` to your Supabase Postgres URI (with `?sslmode=require`), then restart `./scripts/start_product.sh`.

All accounts, custom workspaces, appointments (with atomic `EXCLUDE USING gist` overlap prevention), and call history records save directly to Supabase and show up in both `/dashboard` and `/admin`.

## Verify Everything

```bash
.venv/bin/python scripts/verify_demo.py
.venv/bin/pytest tests
```

## Known Limitations

- Telephony uses the local Asterisk AudioSocket TCP bridge (`:9092`); connecting real PSTN phone numbers requires a SIP trunk / telephony provider (e.g., Exotel, Plivo, Twilio).
- Synthetic barge-in noise clips (`benchmarks/noise/`) are generated with `numpy` and do not capture real room acoustics; barge-in thresholds should always be validated with live calls.
- `VAD_MODE=webrtc` requires optional dependency `webrtcvad-wheels` and falls back to `energy` VAD until installed (`VAD_MODE=silero` works out of the box via `onnxruntime` + `models/silero_vad.onnx`).
- `/admin` defaults to open localhost mode unless `ADMIN_PASSWORD` is set in `.env`.
- Browser microphone access requires HTTPS when deployed outside `localhost`.

## Website (Next.js UI) — `/`, `/build`, `/admin`, `/auth`

The website lives in [`web/`](web) (Next.js 16, Tailwind CSS v4, Framer Motion, TypeScript). It proxies `/api/*` to the FastAPI backend and streams voice over `/ws/call`.

```bash
# 1. Start the backend (port 8000)
./scripts/start_product.sh
# 2. In a second terminal, start the website (port 3000)
cd web && npm install && npm run dev
```

| Route | Purpose |
| --- | --- |
| `http://127.0.0.1:3000/` | Landing page: hero, scroll-linked industry showcase dock, live call modal, how-it-works |
| `/build` | Guest-first receptionist builder (3 steps). Account gate appears on “Launch & Open My Dashboard” |
| `/admin` | Personal business dashboard: KPIs, bookings & calendar, call history & transcripts, receptionist config, phone number |
| `/auth` | Sign in / create account |

- Media slots are centralized in [`web/lib/mediaConfig.ts`](web/lib/mediaConfig.ts): drop `.mp4` / pixel loops in `web/public/media/` and add one line per business to swap a placeholder. `dentist business.mp4` is wired to the Dental card (`web/public/media/dentist-business.mp4`).
- `BACKEND_URL` (default `http://127.0.0.1:8000`) overrides the API proxy target for `npm run build` / `next start`.
- Online docs: `http://127.0.0.1:3000/?workspace=<workspace-id>` is the shareable live-call link for a custom receptionist.

## Real Phone Numbers (Twilio)

Each owner workspace can get a real local phone number from the dashboard (**Business phone number** panel in `/admin`) or via `POST /api/workspaces/<id>/phone`.

1. Add to `.env`:
   ```env
   TWILIO_ACCOUNT_SID=AC...
   TWILIO_AUTH_TOKEN=...
   PUBLIC_BASE_URL=https://your-public-url.example.com
   ```
   `PUBLIC_BASE_URL` must be a public HTTPS URL that reaches this server (for local demos, an `ngrok http 8000` tunnel works).
2. Restart the backend. Click **Get a phone number** in `/admin` (optionally enter an area code). The backend buys a Twilio number, points its voice webhook at `/twilio/voice`, and stores it in the `phone_numbers` table.
3. Incoming calls to that number hit `/twilio/voice` → TwiML opens a Media Streams WebSocket (`/twilio/media`) → bridged to the workspace's receptionist session. Bookings land in the same dashboard.

Without Twilio credentials the endpoint fails cleanly with setup instructions — nothing is faked.
