"""Generates synthetic noise clips (numpy only) and optionally Sarvam TTS test speech clips."""
from __future__ import annotations

import argparse
import asyncio
import sys
import wave
from pathlib import Path

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

SAMPLE_RATE = 16000
OUT_DIR = ROOT_DIR / "benchmarks" / "noise"
SPEECH_SPEAKER = "aditya"  # Distinct from the receptionist speaker ("priya").

# (filename, text, language_code_for_SarvamTTS)
SPEECH_CLIPS: list[tuple[str, str, str]] = [
    ("backchannel_en_hmm.wav", "hmm", "en"),
    ("backchannel_en_okay.wav", "okay", "en"),
    ("backchannel_hi_haan.wav", "haan", "hi"),
    ("backchannel_ta_seri.wav", "seri", "ta"),
    ("true_en_make_it_six.wav", "no wait, make it six", "en"),
    ("true_hi_make_it_six.wav", "नहीं रुको, छह बजे कर दो", "hi"),
    ("true_ta_make_it_six.wav", "இல்ல இருங்க, ஆறு மணிக்கு மாத்துங்க", "ta"),
]


def write_wav(path: Path, samples: np.ndarray) -> None:
    # Clips float32 [-1, 1] signal and writes a 16 kHz mono 16-bit PCM WAV file.
    clipped = np.clip(samples, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm16.tobytes())


def make_keyboard_clicks(rng: np.random.Generator) -> np.ndarray:
    # Generates short bursts of crisp transient keyboard clicks over 1.6 seconds.
    sig = np.zeros(int(SAMPLE_RATE * 1.6), dtype=np.float32)
    click_positions_ms = [150, 240, 310, 460, 520, 610, 880, 950, 1020, 1110, 1230]
    click_len = int(SAMPLE_RATE * 0.012)
    t = np.arange(click_len) / SAMPLE_RATE
    env = np.exp(-t * 320.0)
    for pos_ms in click_positions_ms:
        start = int(SAMPLE_RATE * (pos_ms / 1000.0))
        if start + click_len > len(sig):
            continue
        burst = rng.normal(0.0, 1.0, click_len)
        # High-pass difference emphasizes sharp key-cap click energy.
        burst = np.diff(burst, prepend=0.0)
        sig[start : start + click_len] += 0.35 * burst * env
    return sig


def make_cough_burst(rng: np.random.Generator) -> np.ndarray:
    # Generates two cough-like shaped noise bursts (280 ms and 320 ms).
    sig = np.zeros(int(SAMPLE_RATE * 1.2), dtype=np.float32)
    for start_ms, dur_ms, gain in ((180, 280, 0.42), (620, 320, 0.38)):
        start = int(SAMPLE_RATE * (start_ms / 1000.0))
        length = int(SAMPLE_RATE * (dur_ms / 1000.0))
        t = np.linspace(0.0, 1.0, length)
        env = np.sin(np.pi * t) ** 0.6 * np.exp(-t * 2.4)
        noise = rng.normal(0.0, 1.0, length)
        # Simple 5-tap moving average shapes cough into mid-frequency energy.
        kernel = np.ones(5) / 5.0
        shaped = np.convolve(noise, kernel, mode="same")
        sig[start : start + length] += gain * shaped * env
    return sig


def make_breath_noise(rng: np.random.Generator) -> np.ndarray:
    # Generates two soft filtered-noise breath swells mimicking mic breathing.
    sig = np.zeros(int(SAMPLE_RATE * 1.5), dtype=np.float32)
    for start_ms, dur_ms, gain in ((150, 420, 0.14), (780, 380, 0.12)):
        start = int(SAMPLE_RATE * (start_ms / 1000.0))
        length = int(SAMPLE_RATE * (dur_ms / 1000.0))
        t = np.linspace(0.0, 1.0, length)
        env = np.sin(np.pi * t) ** 2.0
        noise = rng.normal(0.0, 1.0, length)
        kernel = np.ones(11) / 11.0
        filtered = np.convolve(noise, kernel, mode="same")
        sig[start : start + length] += gain * filtered * env
    return sig


def make_door_slam(rng: np.random.Generator) -> np.ndarray:
    # Generates a sharp low-frequency door-slam impulse with short room decay.
    length = int(SAMPLE_RATE * 1.0)
    sig = np.zeros(length, dtype=np.float32)
    start = int(SAMPLE_RATE * 0.25)
    body_len = int(SAMPLE_RATE * 0.28)
    t = np.arange(body_len) / SAMPLE_RATE
    thump = np.sin(2.0 * np.pi * 68.0 * t) * np.exp(-t * 22.0)
    click = rng.normal(0.0, 1.0, body_len) * np.exp(-t * 60.0)
    sig[start : start + body_len] = 0.65 * thump + 0.30 * click
    return sig


def make_fan_hum(rng: np.random.Generator) -> np.ndarray:
    # Generates a steady 1.5 s fan hum combining low harmonics and light air noise.
    length = int(SAMPLE_RATE * 1.5)
    t = np.arange(length) / SAMPLE_RATE
    hum = 0.03 * np.sin(2.0 * np.pi * 100.0 * t) + 0.015 * np.sin(2.0 * np.pi * 200.0 * t)
    air = rng.normal(0.0, 0.015, length)
    return (hum + air).astype(np.float32)


def generate_noise_clips() -> None:
    # Creates all five synthetic numpy noise WAVs in benchmarks/noise/.
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed=42)
    clips = {
        "noise_keyboard_clicks.wav": make_keyboard_clicks(rng),
        "noise_cough_burst.wav": make_cough_burst(rng),
        "noise_breath.wav": make_breath_noise(rng),
        "noise_door_slam.wav": make_door_slam(rng),
        "noise_fan_hum.wav": make_fan_hum(rng),
    }
    for filename, samples in clips.items():
        path = OUT_DIR / filename
        write_wav(path, samples)
        dur_ms = int(len(samples) / SAMPLE_RATE * 1000)
        print(f"Wrote {path.relative_to(ROOT_DIR)} ({dur_ms} ms)")


def print_speech_char_budget() -> int:
    # Prints planned Sarvam TTS clips and exact character count without calling the API.
    total_chars = 0
    print(f"\nPlanned Sarvam TTS clips (model=bulbul:v3, speaker={SPEECH_SPEAKER}):")
    for filename, text, lang in SPEECH_CLIPS:
        count = len(text)
        total_chars += count
        print(f"  {filename:<28} lang={lang}  chars={count:2d}  text={text!r}")
    print(f"Total Sarvam TTS characters: {total_chars}")
    return total_chars


async def generate_speech_clips() -> None:
    # Synthesizes backchannel and true-interruption clips using Sarvam TTS after approval.
    from receptionist.tts import SarvamTTS

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tts = SarvamTTS(speaker=SPEECH_SPEAKER)
    silence = b"\x00\x00" * int(SAMPLE_RATE * 0.25)
    for filename, text, lang in SPEECH_CLIPS:
        chunks = [chunk async for chunk in tts.synthesize(text, language=lang)]
        pcm = b"".join(chunks) + silence
        path = OUT_DIR / filename
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm)
        print(f"Synthesized {path.relative_to(ROOT_DIR)} ({len(pcm)} bytes)")


def parse_args() -> argparse.Namespace:
    # Parses CLI flags controlling whether approved Sarvam speech clips are generated.
    parser = argparse.ArgumentParser(description="Generate noise and speech clips for barge-in benchmarks.")
    parser.add_argument(
        "--generate-speech",
        action="store_true",
        help="Call Sarvam TTS to generate backchannel and true-interruption clips (run only after approving char count).",
    )
    return parser.parse_args()


def main() -> None:
    # Always builds numpy noise clips; only calls Sarvam TTS when explicitly approved.
    args = parse_args()
    generate_noise_clips()
    print_speech_char_budget()
    if args.generate_speech:
        asyncio.run(generate_speech_clips())
    else:
        print("Skipping Sarvam TTS calls. Re-run with --generate-speech after approving the character count above.")


if __name__ == "__main__":
    main()
