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
| Modular Sarvam tuned (`sarvam-105b-conversations`) | 2,884.1 ms p50 / 3,871.3 ms p95 | -58% p50, -78% p95 |
| `gemini-2.5-flash-native-audio-latest` (default thinking) | 2,667.7 ms | Initial realtime probe |
| `gemini-2.5-flash-native-audio-latest` (`thinkingBudget: 0`) | 1,428 ms | Thinking disabled |
| `gemini-3.1-flash-live-preview` (tools + transcripts) | 477 ms | Clean English transcript |
| **`gemini-3.8-live` (new default, tools + transcripts)** | **344 ms** | Clean English transcript, matched VAD |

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
- `VAD_MODE=webrtc` and `VAD_MODE=silero` require optional dependencies (`webrtcvad-wheels`, `onnxruntime`) and fall back to the built-in `energy` VAD until installed.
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
