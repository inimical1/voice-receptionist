"""Integration tests for the WebSocket call endpoint and control protocol."""
import pytest
from fastapi.testclient import TestClient

from receptionist.server import MAX_MESSAGE_BYTES, app


@pytest.fixture
def client():
    # Instantiates FastAPI test client for WebSocket testing.
    return TestClient(app)


def test_ws_ping_pong(client):
    # Verifies that sending a ping text message receives a pong message with matching client timestamp.
    with client.websocket_connect("/ws/call") as ws:
        test_time = 1700000000123
        ws.send_json({"type": "ping", "t": test_time})
        reply = ws.receive_json()
        assert reply.get("type") == "pong"
        assert reply.get("t") == test_time


def test_ws_binary_chunks_counted(client):
    # Confirms that sending sequential binary audio chunks is accepted without errors.
    with client.websocket_connect("/ws/call") as ws:
        chunk_1 = b"\x00\x01\x02\x03" * 80  # 320 bytes
        chunk_2 = b"\x04\x05\x06\x07" * 80
        ws.send_bytes(chunk_1)
        ws.send_bytes(chunk_2)

        # Connection should stay open and accept ping
        ws.send_json({"type": "ping", "t": 999})
        reply = ws.receive_json()
        assert reply.get("type") == "pong"
        assert reply.get("t") == 999


def test_ws_oversized_message_rejected(client):
    # Verifies that sending a binary payload exceeding MAX_MESSAGE_BYTES causes the socket to close with 1009.
    with client.websocket_connect("/ws/call") as ws:
        oversized = b"X" * (MAX_MESSAGE_BYTES + 1024)
        ws.send_bytes(oversized)
        msg = ws.receive()
        assert msg["type"] == "websocket.close"
        assert msg["code"] == 1009


def test_ws_clean_close(client):
    # Confirms that a client-initiated WebSocket close is handled cleanly by the server.
    with client.websocket_connect("/ws/call") as ws:
        ws.send_json({"type": "ping", "t": 100})
        reply = ws.receive_json()
        assert reply.get("type") == "pong"
        ws.close()


def test_ws_loopback(client):
    # Verifies that when loopback is enabled, incoming binary audio chunks are echoed back to the client.
    with client.websocket_connect("/ws/call") as ws:
        # Enable loopback
        ws.send_json({"type": "loopback", "enabled": True})

        # Send test audio chunk
        sample_audio = b"\x12\x34" * 160  # 320 bytes (20ms at 16kHz 16-bit)
        ws.send_bytes(sample_audio)

        echoed = ws.receive_bytes()
        assert echoed == sample_audio

        # Disable loopback
        ws.send_json({"type": "loopback", "enabled": False})
        ws.send_bytes(sample_audio)

        # Confirm ping still works and no binary is echoed
        ws.send_json({"type": "ping", "t": 42})
        pong = ws.receive_json()
        assert pong.get("type") == "pong"
        assert pong.get("t") == 42
