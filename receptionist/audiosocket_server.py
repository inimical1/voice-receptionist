"""Spec-compliant Asterisk AudioSocket TCP bridge (8 kHz s16le <-> 16 kHz CallOrchestrator)."""
from __future__ import annotations

import asyncio
import logging
import os
import struct
import uuid
from pathlib import Path
from typing import Any

import numpy as np

from receptionist.config import BusinessConfig, load_business_config
from receptionist.session_factory import create_call_session

logger = logging.getLogger("receptionist.audiosocket")

# AudioSocket TLV frame types (Asterisk res_audiosocket / app_audiosocket spec)
FRAME_HANGUP = 0x00
FRAME_UUID = 0x01
FRAME_DTMF = 0x03
FRAME_AUDIO = 0x10
FRAME_ERROR = 0xFF

PCM_8K_20MS_BYTES = 320   # 160 samples * 2 bytes
PCM_16K_20MS_BYTES = 640  # 320 samples * 2 bytes


def encode_frame(msg_type: int, payload: bytes = b"") -> bytes:
    # Encodes one AudioSocket packet: 1-byte type + 2-byte big-endian length + payload.
    return struct.pack(">BH", msg_type, len(payload)) + payload


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes] | None:
    # Reads one AudioSocket TLV packet from the TCP stream; returns None on clean EOF.
    try:
        header = await reader.readexactly(3)
    except asyncio.IncompleteReadError:
        return None
    msg_type, length = struct.unpack(">BH", header)
    if length == 0:
        return msg_type, b""
    try:
        payload = await reader.readexactly(length)
    except asyncio.IncompleteReadError:
        return None
    return msg_type, payload


def resample_8k_to_16k(pcm_8k: bytes) -> bytes:
    # Upsamples 8 kHz signed 16-bit mono PCM to 16 kHz using linear interpolation.
    if len(pcm_8k) < 2:
        return b""
    samples = np.frombuffer(pcm_8k, dtype=np.int16).astype(np.float32)
    n = len(samples)
    if n == 1:
        return np.repeat(samples, 2).astype(np.int16).tobytes()
    out = np.empty(n * 2, dtype=np.float32)
    out[0::2] = samples
    out[1:-1:2] = 0.5 * (samples[:-1] + samples[1:])
    out[-1] = samples[-1]
    return np.clip(out, -32768.0, 32767.0).astype(np.int16).tobytes()


def resample_16k_to_8k(pcm_16k: bytes) -> bytes:
    # Downsamples 16 kHz signed 16-bit mono PCM to 8 kHz by averaging adjacent pairs.
    if len(pcm_16k) < 4:
        return b""
    samples = np.frombuffer(pcm_16k, dtype=np.int16).astype(np.float32)
    usable = (len(samples) // 2) * 2
    averaged = 0.5 * (samples[:usable:2] + samples[1:usable:2])
    return np.clip(averaged, -32768.0, 32767.0).astype(np.int16).tobytes()


class AudioSocketTransportAdapter:
    """Adapts CallOrchestrator outgoing audio/JSON messages to an Asterisk AudioSocket stream."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        self._closed = False
        self._out_buf = bytearray()

    async def send_json(self, data: dict[str, Any]) -> None:
        # Handles interrupt by clearing any buffered outgoing PCM; logs control events.
        if data.get("type") == "interrupt":
            self._out_buf.clear()
        logger.debug("AudioSocket event: %s", data.get("type"))

    async def send_bytes(self, data: bytes) -> None:
        # Downsamples 16 kHz TTS PCM to 8 kHz and sends 20 ms AudioSocket audio frames.
        if self._closed or self.writer.is_closing():
            return
        pcm_8k = resample_16k_to_8k(data)
        self._out_buf.extend(pcm_8k)
        while len(self._out_buf) >= PCM_8K_20MS_BYTES:
            chunk = bytes(self._out_buf[:PCM_8K_20MS_BYTES])
            del self._out_buf[:PCM_8K_20MS_BYTES]
            self.writer.write(encode_frame(FRAME_AUDIO, chunk))
        await self.writer.drain()

    def close(self) -> None:
        # Marks transport closed and discards queued outgoing audio.
        self._closed = True
        self._out_buf.clear()


class AudioSocketServer:
    """Async TCP server connecting Asterisk AudioSocket channels to CallOrchestrator."""

    def __init__(
        self,
        config: BusinessConfig,
        host: str = "0.0.0.0",
        port: int = 9092,
    ) -> None:
        self.config = config
        self.host = host
        self.port = port
        self._server: asyncio.base_events.Server | None = None

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Handles one Asterisk call session from UUID handshake through hangup.
        adapter = AudioSocketTransportAdapter(writer)
        orchestrator = create_call_session(adapter, self.config, transport_name="audiosocket")
        call_ctx = getattr(orchestrator, "call_context", None)
        in_buf = bytearray()
        call_uuid = "unknown"
        asyncio.create_task(orchestrator.warm_up())

        try:
            while True:
                packet = await read_frame(reader)
                if packet is None:
                    break
                msg_type, payload = packet

                if msg_type == FRAME_UUID and len(payload) == 16:
                    call_uuid = str(uuid.UUID(bytes=payload))
                    if isinstance(call_ctx, dict):
                        call_ctx["call_uuid"] = call_uuid
                    logger.info("AudioSocket call connected: uuid=%s", call_uuid)
                elif msg_type == FRAME_AUDIO:
                    in_buf.extend(resample_8k_to_16k(payload))
                    while len(in_buf) >= PCM_16K_20MS_BYTES:
                        chunk = bytes(in_buf[:PCM_16K_20MS_BYTES])
                        del in_buf[:PCM_16K_20MS_BYTES]
                        await orchestrator.handle_binary_frame(chunk)
                elif msg_type == FRAME_DTMF:
                    logger.info("AudioSocket DTMF received on %s: %s", call_uuid, payload.decode("ascii", errors="ignore"))
                elif msg_type == FRAME_HANGUP:
                    logger.info("AudioSocket hangup received: uuid=%s", call_uuid)
                    break
                elif msg_type == FRAME_ERROR:
                    logger.warning("AudioSocket error frame on %s: %r", call_uuid, payload)
                    break
        except Exception as exc:
            logger.error("AudioSocket session error (%s): %s", call_uuid, exc)
        finally:
            adapter.close()
            await orchestrator.close()
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            logger.info("AudioSocket call ended: uuid=%s", call_uuid)

    async def start(self) -> None:
        # Starts listening for incoming Asterisk AudioSocket TCP connections.
        if self._server is not None:
            return
        self._server = await asyncio.start_server(self.handle_client, self.host, self.port)
        logger.info("AudioSocket server listening on %s:%d", self.host, self.port)

    @property
    def is_running(self) -> bool:
        # Returns True while the AudioSocket TCP listener is active.
        return self._server is not None and self._server.is_serving()

    async def stop(self) -> None:
        # Gracefully shuts down the AudioSocket TCP listener.
        if self._server is None:
            return
        self._server.close()
        await self._server.wait_closed()
        self._server = None
        logger.info("AudioSocket server stopped.")


async def _run_standalone() -> None:
    # Runs the AudioSocket TCP bridge standalone for local Asterisk testing.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    cfg_path = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
    cfg = load_business_config(cfg_path)
    host = os.environ.get("AUDIOSOCKET_HOST", "0.0.0.0")
    port = int(os.environ.get("AUDIOSOCKET_PORT", "9092"))
    srv = AudioSocketServer(cfg, host=host, port=port)
    await srv.start()
    try:
        while True:
            await asyncio.sleep(3600)
    except (KeyboardInterrupt, asyncio.CancelledError):
        await srv.stop()


if __name__ == "__main__":
    asyncio.run(_run_standalone())
