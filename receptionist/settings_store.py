"""Configuration persistence, timestamped backups, rollback, and DB admin helpers."""
from __future__ import annotations

import datetime
import shutil
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from receptionist.config import BusinessConfig
from receptionist.db import get_connection

ROOT_DIR = Path(__file__).resolve().parent.parent
BUSINESSES_DIR = ROOT_DIR / "config" / "businesses"
SALON_CONFIG_PATH = BUSINESSES_DIR / "salon.yaml"
SETTINGS_PATH = ROOT_DIR / "config" / "settings.yaml"
BACKUP_DIR = ROOT_DIR / "config" / "backups"

DEFAULT_SETTINGS: dict[str, Any] = {
    "setup_completed": True,
    "active_context": "salon",
    "active_pipeline": "gemini_live",
    "active_agent": "universal_receptionist",
    "gemini_live_model": "gemini-3.8-live",
    "gemini_live_voice": "Aoede",
    "llm_model": "sarvam-105b-conversations",
    "stt_model": "saaras:v4",
    "tts_model": "bulbul:v3",
    "tts_speaker": "priya",
    "vad_mode": "energy",
    "vad_hangover_ms": 450,
    "vad_energy_threshold": 500,
    "barge_in_threshold": 1200,
    "barge_in_ms": 260,
    "backchannel_max_ms": 240,
    "duck_enabled": True,
    "duck_ms": 120,
    "audiosocket_host": "0.0.0.0",
    "audiosocket_port": 9092,
    "transfer_extension": "200",
    # Provider matrix enable/disable and stage-wise cloud pipeline selection.
    "disabled_providers": ["grok", "elevenlabs"],
    "stage_stt": "sarvam",
    "stage_llm": "sarvam",
    "stage_tts": "sarvam",
    # Local AI server endpoints (Whisper-compatible STT, Ollama-compatible LLM, Piper-compatible TTS).
    "local_stt_url": "http://127.0.0.1:8081/inference",
    "local_stt_model": "base.en",
    "local_llm_url": "http://127.0.0.1:11434/v1",
    "local_llm_model": "qwen2.5:0.5b-instruct",
    "local_tts_url": "http://127.0.0.1:5002",
    "local_tts_model": "en_US-amy-medium",
}

PIPELINES_CATALOG: list[dict[str, Any]] = [
    {
        "id": "gemini_live",
        "name": "Gemini Live Realtime (Speech-to-Speech ⭐)",
        "stt": "Native audio input (multilingual)",
        "llm": "gemini-3.8-live",
        "tts": "Native audio output (Aoede)",
        "transports": ["LiveKit WebRTC", "WebSocket", "Asterisk AudioSocket"],
        "cost": "Free tier (GEMINI_API_KEY)",
    },
    {
        "id": "deepgram_gemini",
        "name": "Deepgram Streaming + Gemini Flash",
        "stt": "Deepgram nova-3",
        "llm": "gemini-2.5-flash (OpenAI-compat)",
        "tts": "Deepgram aura-asteria-en (16 kHz raw PCM)",
        "transports": ["LiveKit WebRTC", "WebSocket", "Asterisk AudioSocket"],
        "cost": "Free ($200 Deepgram credit + Gemini free tier)",
    },
    {
        "id": "modular_sarvam",
        "name": "Sarvam Modular (Best for Hindi / Tamil / Hinglish)",
        "stt": "saaras:v4",
        "llm": "sarvam-105b / sarvam-105b-conversations",
        "tts": "bulbul:v3 (priya)",
        "transports": ["LiveKit WebRTC", "WebSocket", "Asterisk AudioSocket"],
        "cost": "Cloud API (Sarvam credits)",
    },
    {
        "id": "local_ai",
        "name": "Local AI (Offline: Whisper + Ollama + Piper)",
        "stt": "Whisper base.en (local)",
        "llm": "qwen2.5:0.5b-instruct (local)",
        "tts": "Piper en_US-amy-medium (local)",
        "transports": ["LiveKit WebRTC", "WebSocket", "Asterisk AudioSocket"],
        "cost": "Free (fully offline, no API keys)",
    },
    {
        "id": "stage_cloud",
        "name": "Cloud Pipeline (Stage-wise Composer)",
        "stt": "Configurable stage_stt",
        "llm": "Configurable stage_llm",
        "tts": "Configurable stage_tts",
        "transports": ["LiveKit WebRTC", "WebSocket", "Asterisk AudioSocket"],
        "cost": "Depends on selected cloud providers",
    },
    {
        "id": "offline_mock",
        "name": "Offline Demo / Mock Pipeline",
        "stt": "MockSTT (scripted multi-turn)",
        "llm": "MockLLMClient (DB-backed tools)",
        "tts": "MockTTS (440 Hz tone)",
        "transports": ["LiveKit WebRTC", "WebSocket", "Asterisk AudioSocket"],
        "cost": "Free (₹0, offline)",
    },
    {
        "id": "asterisk_audiosocket",
        "name": "Asterisk PBX Bridge (8 kHz → 16 kHz)",
        "stt": "Active STT provider",
        "llm": "Active LLM provider",
        "tts": "Active TTS provider",
        "transports": ["Asterisk AudioSocket TCP :9092"],
        "cost": "Free locally with softphone (Linphone/Zoiper)",
    },
]

AVAILABLE_SPEAKERS = [
    "priya", "ritu", "neha", "pooja", "simran", "kavya", "shreya", "kavitha",
    "shubh", "aditya", "rahul", "rohan", "amit", "dev", "kabir",
]

AVAILABLE_MODELS = [
    "sarvam-105b",
    "sarvam-105b-conversations",
    "sarvam-30b",
]


def _backup_file(path: Path) -> str | None:
    # Copies the current YAML file to config/backups/ with a UTC timestamp before saving.
    if not path.exists():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    backup_name = f"{path.stem}_{stamp}{path.suffix}"
    shutil.copy2(path, BACKUP_DIR / backup_name)
    return backup_name


def list_business_contexts() -> list[dict[str, str]]:
    # Lists every valid business YAML template in config/businesses/.
    if not BUSINESSES_DIR.exists():
        return []
    contexts: list[dict[str, str]] = []
    for path in sorted(BUSINESSES_DIR.glob("*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            biz = raw.get("business") or {}
            contexts.append({
                "id": path.stem,
                "name": str(biz.get("name", path.stem)),
                "type": str(biz.get("type", "business")),
            })
        except Exception:
            continue
    return contexts


def get_active_business_config_path() -> Path:
    # Resolves the YAML path for the currently active business context.
    ctx = str(load_settings().get("active_context", "salon")).strip()
    if ctx and "/" not in ctx and "\\" not in ctx and ".." not in ctx:
        candidate = BUSINESSES_DIR / f"{ctx}.yaml"
        if candidate.exists():
            return candidate
    return SALON_CONFIG_PATH


def load_settings(path: Path = SETTINGS_PATH) -> dict[str, Any]:
    # Loads engine settings merged cleanly over defaults.
    merged = dict(DEFAULT_SETTINGS)
    if path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(raw, dict):
            merged.update(raw)
    return merged


def save_settings(updates: dict[str, Any], path: Path = SETTINGS_PATH) -> tuple[dict[str, Any], str | None]:
    # Saves validated settings after writing a timestamped backup.
    current = load_settings(path)
    allowed_keys = set(DEFAULT_SETTINGS.keys())
    clean = {k: v for k, v in updates.items() if k in allowed_keys}
    current.update(clean)
    backup_name = _backup_file(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(current, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return current, backup_name


def save_business_config_dict(payload: dict[str, Any], path: Path = SALON_CONFIG_PATH) -> tuple[dict[str, Any], str | None]:
    # Validates structured business config via Pydantic and writes it with backup.
    try:
        validated = BusinessConfig.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(exc.errors()) from exc
    data = validated.model_dump()
    backup_name = _backup_file(path)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return data, backup_name


def save_business_config_yaml(raw_yaml: str, path: Path = SALON_CONFIG_PATH) -> tuple[dict[str, Any], str | None]:
    # Parses raw YAML, validates against BusinessConfig, backs up, and writes safely.
    try:
        parsed = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML syntax: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("YAML root must be a mapping/object.")
    return save_business_config_dict(parsed, path=path)


def list_backups() -> list[dict[str, Any]]:
    # Lists available config backups newest-first without exposing file contents.
    if not BACKUP_DIR.exists():
        return []
    entries = []
    for f in sorted(BACKUP_DIR.glob("*.yaml"), reverse=True):
        stat = f.stat()
        entries.append({
            "name": f.name,
            "target": "settings" if f.name.startswith("settings_") else "salon",
            "size_bytes": stat.st_size,
            "created_at": datetime.datetime.fromtimestamp(stat.st_mtime, datetime.timezone.utc).isoformat(timespec="seconds"),
        })
    return entries


def restore_backup(name: str) -> str:
    # Restores a named backup file back to salon.yaml or settings.yaml safely.
    if "/" in name or "\\" in name or ".." in name or not name.endswith(".yaml"):
        raise ValueError("Invalid backup filename.")
    src = BACKUP_DIR / name
    if not src.exists():
        raise FileNotFoundError(f"Backup '{name}' not found.")
    target = SETTINGS_PATH if name.startswith("settings_") else SALON_CONFIG_PATH
    _backup_file(target)
    shutil.copy2(src, target)
    return target.name


def list_appointments(limit: int = 100) -> list[dict[str, Any]]:
    # Fetches recent appointments from Postgres for the Admin UI.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, business_id, service, start_ts, end_ts,
                           customer_name, customer_phone, status, created_at
                    FROM appointments
                    ORDER BY start_ts DESC
                    LIMIT %s;
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
        return [
            {
                "id": r[0],
                "business_id": r[1],
                "service": r[2],
                "start_ts": r[3].isoformat() if hasattr(r[3], "isoformat") else r[3],
                "end_ts": r[4].isoformat() if hasattr(r[4], "isoformat") else r[4],
                "customer_name": r[5],
                "customer_phone": r[6],
                "status": r[7],
                "created_at": r[8].isoformat() if hasattr(r[8], "isoformat") else r[8],
            }
            for r in rows
        ]
    except Exception:
        return []


def cancel_appointment_by_id(appointment_id: int) -> bool:
    # Marks an appointment as cancelled in Postgres (frees the overlap exclusion slot).
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE appointments SET status = 'cancelled' WHERE id = %s AND status = 'booked';",
                (appointment_id,),
            )
            updated = cur.rowcount > 0
        conn.commit()
    return updated
