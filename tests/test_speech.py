"""Unit tests for speech-to-text (STT) and text-to-speech (TTS) providers."""
import io
import wave

import httpx
import pytest

from receptionist.stt import MockSTT, OpenAISTT, SarvamSTT, get_stt_provider, pcm_to_wav
from receptionist.tts import MockTTS, SarvamTTS, get_tts_provider


def test_pcm_to_wav_formatting():
    # Verifies that raw PCM bytes are converted into a valid 16kHz mono WAV container.
    raw_pcm = b"\x00\x01" * 320  # 320 samples
    wav_bytes = pcm_to_wav(raw_pcm, sample_rate=16000, channels=1, sampwidth=2)

    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 320


@pytest.mark.anyio
async def test_mock_stt_transcription():
    # Confirms that MockSTT returns configured text without making external network calls.
    stt = MockSTT("Can I book a facial tomorrow at 2 PM?")
    result = await stt.transcribe(b"\x00" * 640)
    assert result == "Can I book a facial tomorrow at 2 PM?"
    assert stt.call_count == 1


@pytest.mark.anyio
async def test_mock_tts_synthesis():
    # Verifies that MockTTS yields sequential 16kHz PCM chunks for given input text.
    tts = MockTTS(duration_per_word_ms=50)
    chunks = [chunk async for chunk in tts.synthesize("Hello world")]
    assert len(chunks) > 0
    # Each chunk should be 640 bytes (320 samples * 2 bytes)
    assert all(len(c) == 640 for c in chunks)


def test_provider_factory_fallback(monkeypatch):
    # Verifies that when no cloud API keys are present, the factory returns offline mock providers.
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("STT_PROVIDER", raising=False)
    monkeypatch.delenv("TTS_PROVIDER", raising=False)

    stt = get_stt_provider()
    tts = get_tts_provider()
    assert isinstance(stt, MockSTT)
    assert isinstance(tts, MockTTS)


@pytest.mark.anyio
async def test_sarvam_stt_with_mock_http(monkeypatch):
    # Validates Sarvam STT request structure and response decoding using an HTTP mock transport.
    def mock_handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://api.sarvam.ai/speech-to-text"
        assert request.headers.get("api-subscription-key") == "fake_sarvam_key"
        return httpx.Response(200, json={"transcript": "हेयरकट बुक करना है"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler))
    stt = SarvamSTT(api_key="fake_sarvam_key")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    result = await stt.transcribe(b"\x00" * 640, language_code="hi-IN")
    assert result == "हेयरकट बुक करना है"


@pytest.mark.anyio
async def test_openai_stt_with_mock_http(monkeypatch):
    # Validates OpenAI STT request structure and response decoding using an HTTP mock transport.
    def mock_handler(request: httpx.Request) -> httpx.Response:
        assert "audio/transcriptions" in str(request.url)
        assert request.headers.get("Authorization") == "Bearer fake_openai_key"
        return httpx.Response(200, json={"text": "I want to schedule an appointment"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler))
    stt = OpenAISTT(api_key="fake_openai_key", base_url="https://api.openai.com/v1")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    result = await stt.transcribe(b"\x00" * 640)
    assert result == "I want to schedule an appointment"


@pytest.mark.anyio
async def test_sarvam_tts_with_mock_http(monkeypatch):
    # Validates Sarvam TTS request formatting and base64 audio frame chunking using mock transport.
    import base64
    fake_wav = pcm_to_wav(b"\x00" * 640, sample_rate=16000)
    fake_b64 = base64.b64encode(fake_wav).decode("ascii")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://api.sarvam.ai/text-to-speech"
        assert request.headers.get("api-subscription-key") == "fake_sarvam_key"
        return httpx.Response(200, json={"audios": [fake_b64]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler))
    tts = SarvamTTS(api_key="fake_sarvam_key", model="bulbul:v3", speaker="priya")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    chunks = [chunk async for chunk in tts.synthesize("Welcome to the salon!")]
    assert len(chunks) > 0
    assert sum(len(c) for c in chunks) == 640
