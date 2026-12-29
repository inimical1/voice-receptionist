# Barge-in & False-Interruption Log

| Date | Stage / Change | Noise False-Interrupt | Backchannel False-Interrupt | True-Interrupt Detect | stop_ms p50 | stop_ms p95 | Settings |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 2026-12-27 | I0: Baseline (current gating) | 0/15 (0%) | 0/12 (0%) | 9/9 (100%) | 478.7 ms | 792.1 ms | barge_in_threshold=1200.0, barge_in_ms=260, backchannel_max_ms=240, duck=True, energy_threshold=500.0, VAD_MODE=energy |
| 2026-12-27 | I1: Onset-adjusted stop latency (current gating) | 0/15 (0%) | 0/12 (0%) | 9/9 (100%) | 262.7 ms | 297.3 ms | barge_in_threshold=1200.0, barge_in_ms=260, backchannel_max_ms=240, duck=True, energy_threshold=500.0, VAD_MODE=energy |
| 2026-12-27 | I-naive: energy-only (barge_in_ms=20, no backchannel gate) | 12/15 (80%) | 12/12 (100%) | 9/9 (100%) | 14.8 ms | 37.8 ms | barge_in_threshold=1200.0, barge_in_ms=20, backchannel_max_ms=0, duck=True, energy_threshold=500.0, VAD_MODE=energy |
| 2026-12-29 | I4: Silero ONNX VAD + residual echo clip | 3/18 (17%) | 3/12 (25%) | 9/9 (100%) | 336.8 ms | 704.2 ms | barge_in_threshold=1200.0, barge_in_ms=260, backchannel_max_ms=240, duck=True, energy_threshold=500.0, VAD_MODE=silero |
| 2026-12-29 | I5: Silero ONNX VAD + barge_in_threshold + echo clip | 0/18 (0%) | 0/12 (0%) | 9/9 (100%) | 338.6 ms | 1220.9 ms | barge_in_threshold=1200.0, barge_in_ms=260, backchannel_max_ms=240, duck=True, energy_threshold=500.0, VAD_MODE=silero |
