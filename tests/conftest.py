"""Keep unit/integration tests deterministic by defaulting to modular mock pipeline."""
import os

import pytest


@pytest.fixture(autouse=True)
def _force_modular_pipeline_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    # Prevents existing mock WebSocket tests from dialing live Gemini Live sockets.
    if "ACTIVE_PIPELINE" not in os.environ:
        monkeypatch.setenv("ACTIVE_PIPELINE", "modular_sarvam")
