#!/usr/bin/env bash
# Starts the optional local AI stack used by the offline `local_ai` pipeline:
#   Whisper (whisper.cpp server) :8081  — STT  (model: base.en)
#   Ollama                       :11434 — LLM  (model: qwen2.5:0.5b-instruct)
#   Piper TTS HTTP server        :5002  — TTS  (model: en_US-amy-medium)
#
# One-time setup:
#   brew install ollama whisper-cpp
#   ollama pull qwen2.5:0.5b-instruct
#   uv pip install --python .venv/bin/python piper-tts flask
#   mkdir -p ~/.local/share/whisper.cpp && curl -L -o ~/.local/share/whisper.cpp/ggml-base.en.bin \
#     https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin
#   mkdir -p ~/.local/share/piper && for f in en_US-amy-medium.onnx en_US-amy-medium.onnx.json; do \
#     curl -L -o ~/.local/share/piper/$f https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/$f; done
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WHISPER_DIR="${WHISPER_MODEL_DIR:-$HOME/.local/share/whisper.cpp}"

start_if_free() {
  # Starts a background service only when its port is not already listening.
  local port="$1"; shift
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port $port already in use — assuming service is running."
    return
  fi
  nohup "$@" >"/tmp/les-local-ai-$port.log" 2>&1 &
  echo "Started $* (port $port)"
}

start_if_free 11434 env OLLAMA_HOST=127.0.0.1:11434 ollama serve
start_if_free 8081 whisper-server -m "$WHISPER_DIR/ggml-base.en.bin" --port 8081 --host 127.0.0.1
start_if_free 5002 "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/scripts/local_tts_server.py" 5002

sleep 2
echo
echo "Local AI stack endpoints:"
echo "  STT  http://127.0.0.1:8081/inference ($(basename "$WHISPER_DIR")/ggml-base.en.bin)"
echo "  LLM  http://127.0.0.1:11434/v1 (qwen2.5:0.5b-instruct)"
echo "  TTS  http://127.0.0.1:5002 (en_US-amy-medium)"
echo "Refresh the Admin console — the topology shows local models loaded when all three respond."
