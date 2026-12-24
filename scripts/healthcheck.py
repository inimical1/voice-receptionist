"""Diagnostic healthcheck for environment, Postgres, LiveKit, git safety, and live Sarvam APIs."""
from __future__ import annotations

import argparse
import base64
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx
import psycopg
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SERVER_URL = "http://127.0.0.1:8000"
DEFAULT_LIVEKIT_URL = "ws://127.0.0.1:7880"
DEFAULT_SARVAM_LLM_BASE = "https://api.sarvam.ai/v1"
DEFAULT_SARVAM_LLM_MODEL = "sarvam-105b"
REQUIRED_ENV_VARS = ("SARVAM_API_KEY", "DATABASE_URL")
OPTIONAL_ENV_VARS = ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "STT_PROVIDER", "TTS_PROVIDER")

# Patterns matching real API keys or private keys without printing matched values.
SECRET_PATTERNS = (
    re.compile(r"\bsk_[A-Za-z0-9]{4,}_[A-Za-z0-9]{12,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)

GREEN = "\033[92m"
RED = "\033[91m"
RESET = "\033[0m"


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str
    hint: str = ""


def parse_args() -> argparse.Namespace:
    # Parses CLI flags for optional live provider probes and server URL override.
    parser = argparse.ArgumentParser(description="Voice receptionist diagnostic healthcheck.")
    parser.add_argument("--live", action="store_true", help="Run tiny live Sarvam TTS, STT, and chat checks.")
    parser.add_argument("--server-url", default=DEFAULT_SERVER_URL, help="Base URL of the FastAPI server.")
    return parser.parse_args()


def load_env_safely() -> None:
    # Loads .env into the process environment without printing any values.
    env_path = ROOT_DIR / ".env"
    if env_path.exists():
        load_dotenv(dotenv_path=env_path, override=False)


def status_hint(status_code: int) -> str:
    # Maps common HTTP error codes to plain-English troubleshooting hints.
    if status_code in (401, 403):
        return "Bad or revoked API key; verify SARVAM_API_KEY in .env."
    if status_code in (402, 429):
        return "Out of credits or rate-limited; check your Sarvam billing or quota."
    if status_code == 404:
        return "Wrong URL or unknown model; verify endpoint path and model in Sarvam docs."
    if status_code == 400:
        return "Request rejected as invalid; check payload fields against Sarvam docs."
    return f"Provider returned HTTP {status_code}; check service status and request config."


def check_env_vars() -> list[CheckResult]:
    # Checks required and optional env var NAMES only, never inspecting or printing values.
    results: list[CheckResult] = []
    for var_name in REQUIRED_ENV_VARS:
        is_set = bool(os.environ.get(var_name, "").strip())
        results.append(
            CheckResult(
                name=f"env:{var_name}",
                ok=is_set,
                detail="SET" if is_set else "MISSING",
                hint="" if is_set else f"Add {var_name} to .env (or export it in your shell).",
            )
        )

    missing_optional = [name for name in OPTIONAL_ENV_VARS if not os.environ.get(name, "").strip()]
    set_optional = [name for name in OPTIONAL_ENV_VARS if name not in missing_optional]
    summary = f"set=[{', '.join(set_optional) or 'none'}] unset=[{', '.join(missing_optional) or 'none'}]"
    results.append(CheckResult(name="env:optional_names", ok=True, detail=summary))

    if os.environ.get("LLM_BASE_URL", "").strip() and not os.environ.get("LLM_MODEL", "").strip():
        results.append(
            CheckResult(
                name="env:LLM_MODEL_pair",
                ok=False,
                detail="LLM_BASE_URL set, LLM_MODEL missing",
                hint="Set LLM_MODEL in .env whenever LLM_BASE_URL is configured.",
            )
        )
    return results


def check_postgres() -> list[CheckResult]:
    # Verifies Postgres connectivity, appointments table presence, and overlap constraint.
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url:
        return [
            CheckResult(
                name="db:reachable",
                ok=False,
                detail="DATABASE_URL not set",
                hint="Set DATABASE_URL in .env to check Postgres.",
            )
        ]

    try:
        conn = psycopg.connect(db_url, connect_timeout=3)
    except Exception as exc:
        return [
            CheckResult(
                name="db:reachable",
                ok=False,
                detail=f"Connection failed ({type(exc).__name__})",
                hint="Start Postgres with scripts/dev_up.sh and check DATABASE_URL.",
            )
        ]

    results = [CheckResult(name="db:reachable", ok=True, detail="Connected")]
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('public.appointments');")
                table_row = cur.fetchone()
                has_table = bool(table_row and table_row[0])
                results.append(
                    CheckResult(
                        name="db:table_appointments",
                        ok=has_table,
                        detail="Exists" if has_table else "Missing",
                        hint="" if has_table else "Run scripts/dev_up.sh to apply db/supabase_schema.sql.",
                    )
                )

                cur.execute(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conname = 'appointments_no_booked_overlap' AND contype = 'x';"
                )
                has_constraint = cur.fetchone() is not None
                results.append(
                    CheckResult(
                        name="db:overlap_constraint",
                        ok=has_constraint,
                        detail="Exists" if has_constraint else "Missing",
                        hint="" if has_constraint else "Apply db/supabase_schema.sql to restore the overlap EXCLUDE constraint.",
                    )
                )
    except Exception as exc:
        results.append(
            CheckResult(
                name="db:schema_query",
                ok=False,
                detail=f"Query failed ({type(exc).__name__})",
                hint="Check database permissions and re-apply db/supabase_schema.sql.",
            )
        )
    finally:
        conn.close()
    return results


def ws_to_http_url(url: str) -> str:
    # Converts a ws:// or wss:// URL into an http:// or https:// URL for reachability checks.
    parsed = urlparse(url)
    scheme = "https" if parsed.scheme == "wss" else ("http" if parsed.scheme == "ws" else parsed.scheme)
    return parsed._replace(scheme=scheme).geturl()


def check_livekit_and_app(server_url: str) -> list[CheckResult]:
    # Checks LiveKit server reachability, GET /api/business, and GET /api/livekit/token.
    results: list[CheckResult] = []
    livekit_url = os.environ.get("LIVEKIT_URL", DEFAULT_LIVEKIT_URL).strip()
    lk_http = ws_to_http_url(livekit_url)

    try:
        with httpx.Client(timeout=3.0) as client:
            resp = client.get(lk_http)
            results.append(
                CheckResult(
                    name="livekit:reachable",
                    ok=resp.status_code < 500,
                    detail=f"HTTP {resp.status_code} at {lk_http}",
                    hint="" if resp.status_code < 500 else "Restart LiveKit container with scripts/dev_up.sh.",
                )
            )
    except httpx.RequestError as exc:
        results.append(
            CheckResult(
                name="livekit:reachable",
                ok=False,
                detail=f"Unreachable ({type(exc).__name__}) at {lk_http}",
                hint="Start LiveKit with scripts/dev_up.sh and check LIVEKIT_URL.",
            )
        )

    base = server_url.rstrip("/")
    try:
        with httpx.Client(timeout=5.0) as client:
            biz_resp = client.get(f"{base}/api/business")
            results.append(
                CheckResult(
                    name="app:api_business",
                    ok=biz_resp.status_code == 200,
                    detail=f"HTTP {biz_resp.status_code}",
                    hint="" if biz_resp.status_code == 200 else "Check server logs for /api/business errors.",
                )
            )

            tok_resp = client.get(f"{base}/api/livekit/token", params={"name": "healthcheck"})
            has_token = False
            if tok_resp.status_code == 200:
                payload = tok_resp.json()
                has_token = isinstance(payload.get("token"), str) and len(payload["token"]) > 20
            results.append(
                CheckResult(
                    name="app:livekit_token",
                    ok=has_token,
                    detail=f"HTTP {tok_resp.status_code}, token={'present' if has_token else 'missing'}",
                    hint="" if has_token else "Check /api/livekit/token and LiveKit credentials/connectivity.",
                )
            )
    except httpx.RequestError as exc:
        hint = "Start the server: .venv/bin/python -m uvicorn receptionist.server:app --reload --port 8000"
        results.append(CheckResult(name="app:api_business", ok=False, detail=f"Unreachable ({type(exc).__name__})", hint=hint))
        results.append(CheckResult(name="app:livekit_token", ok=False, detail=f"Unreachable ({type(exc).__name__})", hint=hint))

    return results


def check_git_safety() -> list[CheckResult]:
    # Verifies .env is git-ignored and scans tracked files for key-like strings (filenames only).
    results: list[CheckResult] = []
    ignore_proc = subprocess.run(
        ["git", "check-ignore", "-q", ".env"],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
    )
    ignored = ignore_proc.returncode == 0
    results.append(
        CheckResult(
            name="git:env_ignored",
            ok=ignored,
            detail=".env is ignored" if ignored else ".env is NOT ignored",
            hint="" if ignored else "Add .env to .gitignore immediately before staging any files.",
        )
    )

    files_proc = subprocess.run(
        ["git", "ls-files"],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
    )
    flagged_files: list[str] = []
    if files_proc.returncode == 0:
        for rel_path in files_proc.stdout.splitlines():
            file_path = ROOT_DIR / rel_path
            if not file_path.is_file():
                continue
            try:
                content = file_path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if any(pattern.search(content) for pattern in SECRET_PATTERNS):
                flagged_files.append(rel_path)

    clean = len(flagged_files) == 0
    results.append(
        CheckResult(
            name="git:no_tracked_keys",
            ok=clean,
            detail="0 flagged files" if clean else f"Flagged: {', '.join(flagged_files)}",
            hint="" if clean else "Inspect the listed tracked files and remove/rotate any embedded secrets.",
        )
    )
    return results


def check_sarvam_live() -> list[CheckResult]:
    # Runs one tiny Sarvam TTS, STT, and chat completion request and reports HTTP status and size.
    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not api_key:
        return [
            CheckResult(
                name="live:sarvam_tts",
                ok=False,
                detail="Skipped (SARVAM_API_KEY missing)",
                hint="Set SARVAM_API_KEY in .env before running --live.",
            )
        ]

    results: list[CheckResult] = []
    audio_bytes: bytes | None = None
    tts_text = "Hi"

    with httpx.Client(timeout=20.0) as client:
        # 1. Tiny TTS request (single short word)
        try:
            tts_resp = client.post(
                "https://api.sarvam.ai/text-to-speech",
                headers={"api-subscription-key": api_key, "Content-Type": "application/json"},
                json={
                    "text": tts_text,
                    "target_language_code": "en-IN",
                    "speaker": "priya",
                    "model": "bulbul:v3",
                    "speech_sample_rate": 16000,
                },
            )
            ok = tts_resp.status_code == 200
            if ok:
                audios = tts_resp.json().get("audios") or []
                if audios:
                    audio_bytes = base64.b64decode(audios[0])
                else:
                    ok = False
            results.append(
                CheckResult(
                    name="live:sarvam_tts",
                    ok=ok,
                    detail=f"HTTP {tts_resp.status_code}, sent {len(tts_text)} chars, audio={len(audio_bytes) if audio_bytes else 0}B",
                    hint="" if ok else status_hint(tts_resp.status_code),
                )
            )
        except httpx.RequestError as exc:
            results.append(
                CheckResult(
                    name="live:sarvam_tts",
                    ok=False,
                    detail=f"Network error ({type(exc).__name__}), sent {len(tts_text)} chars",
                    hint="Check internet connectivity and DNS access to api.sarvam.ai.",
                )
            )

        # 2. Tiny STT request using the audio produced by TTS
        if audio_bytes:
            try:
                stt_resp = client.post(
                    "https://api.sarvam.ai/speech-to-text",
                    headers={"api-subscription-key": api_key},
                    data={"model": "saaras:v4", "mode": "transcribe"},
                    files={"file": ("probe.wav", audio_bytes, "audio/wav")},
                )
                ok = stt_resp.status_code == 200
                results.append(
                    CheckResult(
                        name="live:sarvam_stt",
                        ok=ok,
                        detail=f"HTTP {stt_resp.status_code}, sent {len(audio_bytes)} audio bytes",
                        hint="" if ok else status_hint(stt_resp.status_code),
                    )
                )
            except httpx.RequestError as exc:
                results.append(
                    CheckResult(
                        name="live:sarvam_stt",
                        ok=False,
                        detail=f"Network error ({type(exc).__name__}), sent {len(audio_bytes)} audio bytes",
                        hint="Check internet connectivity and DNS access to api.sarvam.ai.",
                    )
                )
        else:
            results.append(
                CheckResult(
                    name="live:sarvam_stt",
                    ok=False,
                    detail="Skipped (TTS did not return audio)",
                    hint="Fix live:sarvam_tts first so audio can be sent to STT.",
                )
            )

        # 3. One-line chat completion request
        llm_base = (os.environ.get("LLM_BASE_URL", "").strip() or DEFAULT_SARVAM_LLM_BASE).rstrip("/")
        llm_model = os.environ.get("LLM_MODEL", "").strip() or DEFAULT_SARVAM_LLM_MODEL
        chat_prompt = "Reply with OK."
        try:
            chat_resp = client.post(
                f"{llm_base}/chat/completions",
                headers={
                    "api-subscription-key": api_key,
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": llm_model,
                    "messages": [{"role": "user", "content": chat_prompt}],
                    "max_tokens": 16,
                },
            )
            ok = chat_resp.status_code == 200
            results.append(
                CheckResult(
                    name="live:sarvam_chat",
                    ok=ok,
                    detail=f"HTTP {chat_resp.status_code}, sent {len(chat_prompt)} chars, model={llm_model}, url={llm_base}/chat/completions",
                    hint="" if ok else status_hint(chat_resp.status_code),
                )
            )
        except httpx.RequestError as exc:
            results.append(
                CheckResult(
                    name="live:sarvam_chat",
                    ok=False,
                    detail=f"Network error ({type(exc).__name__}), sent {len(chat_prompt)} chars",
                    hint="Check internet connectivity and LLM_BASE_URL.",
                )
            )

    return results


def print_table(results: list[CheckResult]) -> None:
    # Prints a green/red formatted check table with one-line hints for any failures.
    use_color = sys.stdout.isatty()
    name_w = max(len(r.name) for r in results)
    detail_w = max(len(r.detail) for r in results)
    header = f"{'CHECK':<{name_w}}  STATUS  {'DETAIL':<{detail_w}}  HINT"
    print(header)
    print("-" * len(header))

    for r in results:
        raw_status = "PASS" if r.ok else "FAIL"
        color = GREEN if r.ok else RED
        status_cell = f"{color}{raw_status}{RESET}" if use_color else raw_status
        pad = " " * (6 - len(raw_status))
        print(f"{r.name:<{name_w}}  {status_cell}{pad}  {r.detail:<{detail_w}}  {r.hint}")

    passed = sum(1 for r in results if r.ok)
    failed = len(results) - passed
    print(f"\nSummary: {passed} passed, {failed} failed.")


def check_platform_extras(server_url: str) -> list[CheckResult]:
    # Checks Asterisk ARI, AudioSocket bridge, local AI servers, and provider readiness via admin status.
    results: list[CheckResult] = []
    base = server_url.rstrip("/")
    status: dict = {}
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.get(f"{base}/api/admin/status")
            if resp.status_code == 200:
                status = resp.json()
            else:
                results.append(
                    CheckResult(
                        name="admin:status",
                        ok=False,
                        detail=f"HTTP {resp.status_code}",
                        hint="Admin status requires ADMIN_PASSWORD session; check the backend log.",
                    )
                )
    except httpx.RequestError as exc:
        results.append(CheckResult(name="admin:status", ok=False, detail=f"Unreachable ({type(exc).__name__})"))

    if status:
        ari = status.get("ari") or {}
        results.append(
            CheckResult(
                name="ari:connected",
                ok=bool(ari.get("ok")),
                detail="Connected" if ari.get("ok") else str(ari.get("error") or "Not configured"),
                hint="" if ari.get("ok") else "Start Asterisk with asterisk/docker-compose.asterisk.yml and set ASTERISK_ARI_* in .env.",
            )
        )
        audiosocket = status.get("audiosocket") or {}
        results.append(
            CheckResult(
                name="audiosocket:listening",
                ok=bool(audiosocket.get("ok")),
                detail=f"Port {audiosocket.get('port', '?')}" if audiosocket.get("ok") else str(audiosocket.get("error") or "Off"),
                hint="" if audiosocket.get("ok") else "Set AUDIOSOCKET_ENABLED=1 and restart the backend.",
            )
        )
        local_ai = status.get("local_ai") or {}
        results.append(
            CheckResult(
                name="local_ai:models",
                ok=bool(local_ai.get("connected")),
                detail=f"{local_ai.get('loaded', 0)}/{local_ai.get('total', 3)} models loaded",
                hint="" if local_ai.get("connected") else "Run ./scripts/local_ai_stack.sh to start Whisper, Ollama, and Piper.",
            )
        )
        providers = (status.get("providers") or {}).get("providers") or []
        ready = [p["id"] for p in providers if p.get("status") == "ready"]
        disabled = [p["id"] for p in providers if p.get("status") == "disabled"]
        results.append(
            CheckResult(
                name="providers:matrix",
                ok=len(ready) > 0,
                detail=f"ready=[{', '.join(ready) or 'none'}] disabled=[{', '.join(disabled) or 'none'}]",
                hint="" if ready else "Configure at least one provider API key in .env.",
            )
        )
    return results


def main() -> int:
    # Executes all configured diagnostic checks and returns non-zero if any check fails.
    args = parse_args()
    load_env_safely()

    results: list[CheckResult] = []
    results.extend(check_env_vars())
    results.extend(check_postgres())
    results.extend(check_livekit_and_app(args.server_url))
    results.extend(check_platform_extras(args.server_url))
    results.extend(check_git_safety())
    if args.live:
        results.extend(check_sarvam_live())

    print_table(results)
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
