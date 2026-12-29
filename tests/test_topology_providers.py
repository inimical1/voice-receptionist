"""Tests for the topology providers, stage-wise pipeline composer, local AI probes, and ARI."""
from __future__ import annotations

from pathlib import Path

import pytest

from receptionist import providers, settings_store
from receptionist.ari import probe_ari
from receptionist.config import load_business_config
from receptionist.local_ai import LocalLLM, LocalSTT, LocalTTS, probe_local_ai
from receptionist.session_factory import create_call_session


class _DummyTransport:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.audio: list[bytes] = []

    async def send_json(self, data: dict) -> None:
        self.events.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.audio.append(data)


def test_provider_matrix_states(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Verifies ready / not_ready / disabled classification without leaking key material.
    monkeypatch.setenv("GEMINI_API_KEY", "fake-google")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "fake-dg")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)

    settings = {"disabled_providers": ["grok", "elevenlabs"], "active_pipeline": "gemini_live"}
    matrix = providers.probe_providers(settings, local_probe={"ok": False})
    by_id = {p["id"]: p for p in matrix["providers"]}
    assert by_id["google"]["status"] == "ready"
    assert by_id["google"]["default"] is True
    assert by_id["deepgram"]["status"] == "ready"
    assert by_id["grok"]["status"] == "disabled"
    assert by_id["elevenlabs"]["status"] == "disabled"
    assert by_id["openai"]["status"] == "not_ready"
    assert by_id["local"]["status"] == "not_ready"
    assert matrix["ready_count"] == 2
    assert matrix["total_count"] == len(providers.PROVIDER_CATALOG)


def test_provider_toggle_persists_disabled_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Verifies disabling/enabling providers is saved via settings_store.
    settings_file = tmp_path / "settings.yaml"
    monkeypatch.setattr(settings_store, "SETTINGS_PATH", settings_file)
    settings_store.save_settings({"disabled_providers": []}, path=settings_file)
    saved, _ = settings_store.save_settings({"disabled_providers": ["grok"]}, path=settings_file)
    assert saved["disabled_providers"] == ["grok"]
    assert settings_store.load_settings(settings_file)["disabled_providers"] == ["grok"]


def test_resolve_stage_and_build_stage_adapters(monkeypatch: pytest.MonkeyPatch) -> None:
    # Verifies stage-wise composer selects providers independently and builds adapters.
    monkeypatch.setenv("SARVAM_API_KEY", "fake-sarvam")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "fake-dg")
    settings = {"stage_stt": "deepgram", "stage_llm": "sarvam", "stage_tts": "sarvam"}
    assert providers.resolve_stage("stt", settings) == "deepgram"
    assert providers.resolve_stage("llm", settings) == "sarvam"
    assert providers.resolve_stage("tts", settings) == "sarvam"
    assert providers.build_stt("deepgram") is not None
    assert providers.build_tts("local") is not None
    assert providers.build_llm("local").__class__ is LocalLLM
    assert providers.build_tts("elevenlabs") is None  # key not configured


def test_session_factory_local_ai_and_stage_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    # Verifies the new local_ai and stage_cloud pipelines build an orchestrator with stage adapters.
    cfg = load_business_config(Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml")
    transport = _DummyTransport()
    monkeypatch.setenv("SARVAM_API_KEY", "fake-sarvam")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "fake-dg")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    monkeypatch.setenv("ACTIVE_PIPELINE", "local_ai")
    session = create_call_session(transport, cfg)
    assert isinstance(session.stt, LocalSTT)
    assert isinstance(session.tts, LocalTTS)
    assert isinstance(session.client, LocalLLM)

    monkeypatch.setenv("ACTIVE_PIPELINE", "stage_cloud")
    session = create_call_session(transport, cfg)
    assert type(session.stt).__name__ == "SarvamSTT"
    assert type(session.tts).__name__ == "SarvamTTS"


def test_local_ai_probe_reports_all_stages() -> None:
    # Probe never raises and always reports all three stage entries.
    result = probe_local_ai()
    assert result["total"] == 3
    assert set(result["models"].keys()) == {"stt", "llm", "tts"}
    assert 0 <= result["loaded"] <= 3


def test_ari_probe_without_config(monkeypatch: pytest.MonkeyPatch) -> None:
    # ARI probe reports not configured cleanly when env vars are absent.
    for key in ("ASTERISK_ARI_URL", "ASTERISK_ARI_USERNAME", "ASTERISK_ARI_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    result = probe_ari()
    assert result["ok"] is False
    assert result["configured"] is False
    assert result["active_calls"] == 0


def test_admin_status_includes_topology_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    # The admin status endpoint exposes system summary, providers, topology, and local_ai.
    from fastapi.testclient import TestClient
    from receptionist.server import app

    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    client = TestClient(app)
    data = client.get("/api/admin/status").json()
    assert "system" in data and "topology" in data and "providers" in data and "local_ai" in data
    assert {"providers_ready", "providers_total", "local_models_loaded", "local_models_total"} <= set(data["system"].keys())
    topo = data["topology"]
    assert topo["pbx"]["name"] == "Asterisk"
    assert topo["engine"]["name"] == "AI Engine"
    assert set(topo["engine"]["stages"].keys()) == {"stt", "llm", "tts"}
    assert len(topo["models"]) == 3
    assert len(topo["providers"]) == len(providers.PROVIDER_CATALOG)
    assert {x["id"] for x in topo["legend"]} == {"ready", "disabled", "not_ready", "default"}


def test_disabled_provider_is_excluded_from_stage_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    # Disabling a provider in the matrix must make resolve_stage skip it and build_* refuse it.
    monkeypatch.setenv("SARVAM_API_KEY", "fake-sarvam")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "fake-dg")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini")
    settings = {
        "disabled_providers": ["sarvam", "grok", "elevenlabs"],
        "stage_stt": "sarvam",
        "stage_llm": "sarvam",
        "stage_tts": "sarvam",
    }
    assert providers.provider_enabled("sarvam", settings) is False
    assert providers.resolve_stage("stt", settings) == "deepgram"
    assert providers.resolve_stage("llm", settings) == "gemini"
    assert providers.resolve_stage("tts", settings) == "deepgram"
    assert providers.build_stt("sarvam", settings) is None
    assert providers.build_tts("sarvam", settings) is None
    assert providers.build_llm("sarvam", settings) is None


def test_session_factory_enforces_disabled_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    # A named pipeline whose provider is disabled falls back instead of running the disabled provider.
    from receptionist import session_factory as sf_module

    cfg = load_business_config(Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml")
    transport = _DummyTransport()
    monkeypatch.setenv("SARVAM_API_KEY", "fake-sarvam")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "fake-dg")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini")
    monkeypatch.delenv("ACTIVE_PIPELINE", raising=False)
    monkeypatch.setattr(
        sf_module,
        "load_settings",
        lambda *a, **k: {
            "active_pipeline": "gemini_live",
            "disabled_providers": ["google", "sarvam", "grok", "elevenlabs"],
            "stage_stt": "deepgram",
            "stage_llm": "openai",
            "stage_tts": "deepgram",
        },
    )
    session = create_call_session(transport, cfg)
    assert type(session).__name__ == "CallOrchestrator"
    assert type(session.stt).__name__ in {"DeepgramSTT", "DeepgramStreamingSTT"}
    assert type(session.tts).__name__ == "DeepgramTTS"
