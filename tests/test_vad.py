"""Unit tests for voice activity detection and turn-demarcation state machine."""
import math
import struct

from receptionist.vad import VADEvent, VoiceActivityDetector, compute_rms


def generate_pcm_tone(frequency: float = 440.0, duration_ms: int = 20, amplitude: int = 15000) -> bytes:
    # Generates a synthetic 16-bit 16kHz PCM sine wave frame.
    sample_rate = 16000
    num_samples = int(sample_rate * (duration_ms / 1000.0))
    samples = []
    for i in range(num_samples):
        t = i / sample_rate
        val = int(amplitude * math.sin(2 * math.pi * frequency * t))
        samples.append(val)
    return struct.pack(f"<{num_samples}h", *samples)


def generate_pcm_silence(duration_ms: int = 20) -> bytes:
    # Generates a silent 16-bit 16kHz PCM frame with zero amplitude.
    num_samples = int(16000 * (duration_ms / 1000.0))
    return b"\x00\x00" * num_samples


def test_compute_rms():
    # Verifies that RMS energy is zero for silence and non-zero for audio tones.
    silence = generate_pcm_silence()
    assert compute_rms(silence) == 0.0

    tone = generate_pcm_tone(amplitude=10000)
    rms = compute_rms(tone)
    assert rms > 6000.0


def test_vad_silence_detection():
    # Verifies that continuous silence frames produce SILENCE events.
    vad = VoiceActivityDetector(min_speech_frames=3, hangover_frames=5, energy_threshold=500.0)
    silence = generate_pcm_silence()

    for _ in range(10):
        event, audio = vad.process_frame(silence)
        assert event == VADEvent.SILENCE
        assert audio is None


def test_vad_speech_start_and_end_lifecycle():
    # Verifies the full speech lifecycle from onset to continuation to silence hangover endpoint.
    vad = VoiceActivityDetector(min_speech_frames=3, hangover_frames=5, energy_threshold=500.0)
    silence = generate_pcm_silence()
    tone = generate_pcm_tone(amplitude=8000)

    # 1. Send 2 frames of tone (not yet enough to cross min_speech_frames of 3)
    e1, _ = vad.process_frame(tone)
    e2, _ = vad.process_frame(tone)
    assert e1 == VADEvent.SILENCE
    assert e2 == VADEvent.SILENCE

    # 2. 3rd frame triggers SPEECH_START
    e3, _ = vad.process_frame(tone)
    assert e3 == VADEvent.SPEECH_START

    # 3. 4th frame continues speech
    e4, _ = vad.process_frame(tone)
    assert e4 == VADEvent.SPEECH_CONTINUE

    # 4. Send 4 frames of silence (below hangover limit of 5)
    for _ in range(4):
        event, _ = vad.process_frame(silence)
        assert event == VADEvent.SPEECH_CONTINUE

    # 5. 5th frame of silence triggers SPEECH_END and emits buffered audio
    e_end, speech_audio = vad.process_frame(silence)
    assert e_end == VADEvent.SPEECH_END
    assert speech_audio is not None
    assert len(speech_audio) > 0


def test_vad_rejects_brief_noise_spikes():
    # Verifies that isolated single-frame noise spikes do not trigger speech start.
    vad = VoiceActivityDetector(min_speech_frames=3, hangover_frames=5, energy_threshold=500.0)
    silence = generate_pcm_silence()
    tone = generate_pcm_tone(amplitude=12000)

    # Single spike followed by silence
    e1, _ = vad.process_frame(tone)
    assert e1 == VADEvent.SILENCE
    e2, _ = vad.process_frame(silence)
    assert e2 == VADEvent.SILENCE
    assert vad.is_speech_active is False


def test_barge_in_gating_ignores_short_burst_and_backchannel():
    # Verifies sustained-speech gating ignores noise and backchannels below threshold/duration.
    vad = VoiceActivityDetector(
        barge_in_threshold=1200.0,
        barge_in_ms=300,
        backchannel_max_ms=260,
        duck_enabled=True,
        duck_ms=120,
    )
    silence = generate_pcm_silence()
    low_hum = generate_pcm_tone(amplitude=1000)  # RMS ~707 < 1200
    loud = generate_pcm_tone(amplitude=10000)

    # Low hum never triggers duck or barge_in
    for _ in range(20):
        assert vad.process_barge_in_frame(low_hum) is None

    # 6 loud frames (120ms) trigger duck, then stopping triggers unduck + ignored count
    actions = [vad.process_barge_in_frame(loud) for _ in range(6)]
    assert actions[-1] == "duck"
    assert vad.process_barge_in_frame(silence) == "unduck"
    assert vad.backchannel_ignored_count == 1

    # 16 consecutive loud frames (320ms > 300ms and > 260ms) trigger barge_in
    triggered = [vad.process_barge_in_frame(loud) for _ in range(16)]
    assert "barge_in" in triggered


def test_create_vad_falls_back_to_energy():
    # Confirms unknown/optional VAD modes safely fall back to energy VoiceActivityDetector.
    from receptionist.vad import create_vad

    for mode in ("energy", "webrtc", "silero", "unknown"):
        det = create_vad(mode=mode)
        assert isinstance(det, VoiceActivityDetector)
