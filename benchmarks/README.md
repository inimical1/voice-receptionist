# Voice Receptionist Latency Benchmarks

This directory contains reference audio clips, benchmark scripts, and latency measurements for the salon voice receptionist pipeline.

## Audio Clips Specification
All audio clips must be recorded in **16 kHz sample rate, 16-bit linear PCM, mono WAV format**.
Place the recorded files in `benchmarks/audio/`.

Leave approximately 200–500ms of natural silence at the beginning and end of each recording.

### Reference Sentences to Record (8 Clips)

| Filename | Language | Type | Tool Required | Spoken Sentence |
| :--- | :--- | :--- | :--- | :--- |
| `en_avail_haircut.wav` | English | Inquire | `check_availability` | "Do you have any haircut slots available tomorrow afternoon?" |
| `en_book_haircut.wav` | English | Booking | `book` | "Please book a haircut for Rahul at 10 AM tomorrow, phone 9876543210, I confirm." |
| `en_info_hours.wav` | English | FAQ | None | "What are your opening hours on Saturday?" |
| `hi_avail_facial.wav` | Hindi | Inquire | `check_availability` | "क्या कल दोपहर को फेशियल के लिए कोई स्लॉट खाली है?"<br>*(Kya kal dopahar ko facial ke liye koi slot khali hai?)* |
| `hi_info_price.wav` | Hindi | FAQ | None | "हेयरकट और दाढ़ी ट्रिम कराने का कितना चार्ज है?"<br>*(Haircut aur daadhi trim karane ka kitna charge hai?)* |
| `ta_avail_haircut.wav` | Tamil | Inquire | `check_availability` | "நாளைக்கு மாலை ஹேர்கட் செய்ய நேரம் கிடைக்குமா?"<br>*(Naalaikku maalai haircut seyya neram kidaikkumaa?)* |
| `ta_info_hours.wav` | Tamil | FAQ | None | "ஞாயிற்றுக்கிழமைகளில் கடை எத்தனை மணிக்கு திறப்பீர்கள்?"<br>*(Gnayitrukkizhamaiyil kadai ethanai manikku thirappeergal?)* |
| `hinglish_info_walkin.wav` | Hinglish | FAQ | None | "Bhai haircut ka price kitna hai aur walk-in allowed hai kya?" |

---

## Recording Helper

You can record directly on macOS using `ffmpeg` or `sox`:

```bash
# Example recording with ffmpeg:
ffmpeg -f avfoundation -i ":0" -ar 16000 -ac 1 -c:a pcm_s16le benchmarks/audio/en_avail_haircut.wav
```

Or record in QuickTime / Audacity and export as WAV (16,000 Hz, 16-bit Mono).

---

## Running the Benchmark

Once the clips are placed in `benchmarks/audio/`, run:

```bash
# Run baseline benchmark (e.g. 5 runs per clip)
.venv/bin/python scripts/bench_latency.py --runs 5
```

The script will:
1. Run each clip through VAD $\to$ STT $\to$ LLM (with PostgreSQL tools) $\to$ TTS.
2. Measure `hangover_ms`, `stt_ms`, `llm_first_token_ms`, `llm_ms`, `tts_first_chunk_ms`, and `response_ms`.
3. Print summary tables (p50, p95).
4. Save raw run records to `benchmarks/results/benchmark_<timestamp>.csv`.
5. Automatically clean up test bookings created during the benchmark.
