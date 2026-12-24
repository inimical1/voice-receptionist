"""Tiny Piper HTTP server used by the local_ai pipeline (POST / {"text": ...} -> WAV)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PIPER_BIN = str(Path(__file__).resolve().parent.parent / ".venv" / "bin" / "piper")
DEFAULT_MODEL = Path.home() / ".local" / "share" / "piper" / "en_US-amy-medium.onnx"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: A002
        pass

    def _synthesize(self, text: str) -> bytes:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            out = tmp.name
        proc = subprocess.run(
            [PIPER_BIN, "-m", str(DEFAULT_MODEL), "-f", out],
            input=text.encode("utf-8"),
            capture_output=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", "ignore")[:200])
        data = Path(out).read_bytes()
        Path(out).unlink(missing_ok=True)
        return data

    def do_GET(self):
        qs = parse_qs(urlparse(self.path).query)
        if "text" in qs:
            self._send(qs["text"][0])
        else:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True, "model": DEFAULT_MODEL.name}).encode())

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b"{}"
        try:
            text = str(json.loads(body.decode("utf-8") or "{}").get("text", ""))
        except Exception:
            text = ""
        if not text:
            self.send_response(400)
            self.end_headers()
            return
        self._send(text)

    def _send(self, text: str):
        try:
            wav = self._synthesize(text)
        except Exception as exc:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(str(exc).encode())
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(wav)))
        self.end_headers()
        self.wfile.write(wav)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5002
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
