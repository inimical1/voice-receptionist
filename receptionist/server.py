"""FastAPI application with static page serving, WebSocket, and LiveKit WebRTC call handling."""
import asyncio
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from receptionist.account_api import router as account_router
from receptionist.admin_api import router as admin_router
from receptionist.audiosocket_server import AudioSocketServer
from receptionist.settings_store import BUSINESSES_DIR, get_active_business_config_path, load_settings
from receptionist.config import BusinessConfig, load_business_config
from receptionist.livekit_service import (
    LIVEKIT_URL,
    create_caller_token,
    get_or_create_session,
)
from receptionist.ratelimit import RateLimitMiddleware, _env_int, limiter
from receptionist.session_factory import create_call_session
from receptionist.telemetry import telemetry
from receptionist.telephony import (
    build_voice_twiml,
    public_base_url,
    resolve_workspace_for_twilio,
    run_twilio_media_session,
)
from receptionist.workspaces import load_workspace_business_config, load_workspace_voice_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
telemetry.install_log_handler()
logger = logging.getLogger("receptionist.server")

MAX_MESSAGE_BYTES = 64 * 1024  # 64 KB limit to prevent oversized payload abuse
WEB_DIR = Path(__file__).parent / "web"
CONFIG_PATH = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
_audiosocket_server: AudioSocketServer | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Starts optional Asterisk AudioSocket TCP bridge when AUDIOSOCKET_ENABLED=1.
    global _audiosocket_server
    enabled = os.environ.get("AUDIOSOCKET_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
    if enabled:
        cfg = load_business_config(get_active_business_config_path())
        host = os.environ.get("AUDIOSOCKET_HOST", "0.0.0.0")
        port = int(os.environ.get("AUDIOSOCKET_PORT", "9092"))
        _audiosocket_server = AudioSocketServer(cfg, host=host, port=port)
        await _audiosocket_server.start()
    try:
        yield
    finally:
        if _audiosocket_server is not None:
            await _audiosocket_server.stop()
            _audiosocket_server = None


app = FastAPI(title="Voice Receptionist Server", lifespan=lifespan)
app.add_middleware(RateLimitMiddleware)
app.include_router(admin_router)
app.include_router(account_router)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
ASSETS_DIR = WEB_DIR / "assets"
if ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")


@app.get("/")
async def get_index() -> FileResponse:
    # Serves the main browser interface HTML page.
    return FileResponse(WEB_DIR / "index.html")


@app.get("/worklet.js")
async def get_worklet() -> FileResponse:
    # Serves the AudioWorklet processor script directly.
    return FileResponse(WEB_DIR / "worklet.js", media_type="application/javascript")


@app.get("/style.css")
async def get_stylesheet() -> FileResponse:
    # Serves the frontend stylesheet.
    return FileResponse(WEB_DIR / "style.css", media_type="text/css")


@app.get("/app.js")
async def get_script() -> FileResponse:
    # Serves the frontend application JavaScript bundle.
    return FileResponse(WEB_DIR / "app.js", media_type="application/javascript")


@app.get("/livekit-client.min.js")
async def get_livekit_client() -> FileResponse:
    # Serves the standalone LiveKit client JavaScript library.
    return FileResponse(WEB_DIR / "livekit-client.min.js", media_type="application/javascript")


def _resolve_business_config(workspace: str | None = None, context: str | None = None) -> BusinessConfig:
    # Loads a custom owner workspace config when requested, else a named demo context, else active global.
    if workspace:
        custom_cfg = load_workspace_business_config(workspace)
        if custom_cfg is not None:
            return custom_cfg
    if context and "/" not in context and "\\" not in context and ".." not in context:
        candidate = BUSINESSES_DIR / f"{context}.yaml"
        if candidate.exists():
            return load_business_config(candidate)
    return load_business_config(get_active_business_config_path())


@app.get("/api/contexts")
async def get_public_contexts() -> dict[str, Any]:
    # Lists demo business templates (public info only) so guests and the builder can pick one.
    contexts: list[dict[str, Any]] = []
    if BUSINESSES_DIR.exists():
        for path in sorted(BUSINESSES_DIR.glob("*.yaml")):
            try:
                cfg = load_business_config(path)
            except Exception:
                continue
            contexts.append({
                "id": path.stem,
                "name": cfg.business.name,
                "type": cfg.business.type,
                "timezone": cfg.business.timezone,
                "languages": cfg.business.languages,
                "hours": cfg.business.hours,
                "services": [
                    {"name": s.name, "duration_minutes": s.duration_minutes, "price_inr": s.price_inr}
                    for s in cfg.services
                ],
                "faqs": [{"question": f.question, "answer": f.answer} for f in cfg.faqs],
                "handoff_message": cfg.handoff_message,
                "tone": cfg.tone,
            })
    return {"active_context": load_settings().get("active_context", "salon"), "contexts": contexts}


@app.get("/api/business")
async def get_business_info(workspace: str | None = None, context: str | None = None) -> dict[str, Any]:
    # Returns public details for the active demo context, a named context, or a custom workspace.
    config = _resolve_business_config(workspace, context)
    return {
        "name": config.business.name,
        "type": config.business.type,
        "business_id": config.business_id or config.business.type,
        "timezone": config.business.timezone,
        "languages": config.business.languages,
        "hours": config.business.hours,
        "services": [
            {
                "name": s.name,
                "duration_minutes": s.duration_minutes,
                "price": s.price_inr,
            }
            for s in config.services
        ],
    }


@app.get("/api/livekit/token")
async def get_livekit_token(
    name: str = "Caller",
    workspace: str | None = None,
    context: str | None = None,
) -> dict[str, Any]:
    # Generates a LiveKit WebRTC access token for a unique per-call room and connects the agent.
    # Never trusts a client-supplied room name so callers cannot join another workspace's call.
    suffix = secrets.token_hex(6)
    if workspace:
        effective_room = f"ws-{workspace}-{suffix}"
    elif context:
        safe_ctx = "".join(ch for ch in context if ch.isalnum() or ch in "-_")[:24] or "demo"
        effective_room = f"ctx-{safe_ctx}-{suffix}"
    else:
        effective_room = f"salon-room-{suffix}"
    caller_id = f"caller-{int(time.time() * 1000)}-{secrets.token_hex(2)}"
    token = create_caller_token(room_name=effective_room, caller_identity=caller_id, caller_name=name)

    # Automatically ensure the receptionist agent is active in this room
    config = _resolve_business_config(workspace, context)
    voice_settings = load_workspace_voice_settings(workspace) if workspace else {}
    try:
        await get_or_create_session(room_name=effective_room, config=config, voice_settings=voice_settings)
    except Exception as err:
        logger.warning(f"Could not connect agent to LiveKit room: {err}")

    return {
        "url": LIVEKIT_URL,
        "token": token,
        "room": effective_room,
        "identity": caller_id,
    }


async def stats_logger(stats: dict[str, Any], stop_event: asyncio.Event) -> None:
    # Periodically logs audio metrics once per second during an active call session.
    while not stop_event.is_set():
        await asyncio.sleep(1.0)
        chunks = stats["chunks"]
        bytes_count = stats["bytes"]
        max_gap = stats["max_gap_ms"]
        stats["chunks"] = 0
        stats["bytes"] = 0
        stats["max_gap_ms"] = 0.0
        if chunks > 0 or bytes_count > 0:
            logger.info(
                f"[Call Metrics] Chunks/sec: {chunks}, Bytes/sec: {bytes_count}, Longest gap: {max_gap:.1f}ms"
            )


@app.websocket("/ws/call")
async def websocket_call(websocket: WebSocket) -> None:
    # Handles bidirectional WebSocket audio streaming, VAD orchestration, and ping-pong messages.
    # Applies the per-IP call-start rate limit before accepting the session.
    ws_ip = (websocket.client.host if websocket.client else "unknown")
    call_limit = _env_int("RATE_LIMIT_CALLS_PER_MIN", 30)
    if not limiter.allow(f"/ws/call:{ws_ip}", limit=call_limit, window_s=60.0):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    logger.info("WebSocket client connected to /ws/call")

    workspace = websocket.query_params.get("workspace")
    context = websocket.query_params.get("context")
    config = _resolve_business_config(workspace, context)
    voice_settings = load_workspace_voice_settings(workspace) if workspace else {}
    orchestrator = create_call_session(
        websocket,
        config,
        transport_name="websocket",
        voice_settings=voice_settings,
    )
    asyncio.create_task(orchestrator.warm_up())

    stats: dict[str, Any] = {
        "chunks": 0,
        "bytes": 0,
        "max_gap_ms": 0.0,
        "last_time": None,
    }
    stop_logging = asyncio.Event()
    logger_task = asyncio.create_task(stats_logger(stats, stop_logging))

    try:
        while True:
            message = await websocket.receive()
            msg_type = message.get("type")

            if msg_type == "websocket.disconnect":
                break

            # Handle binary audio chunks
            if "bytes" in message and message["bytes"] is not None:
                data = message["bytes"]
                if len(data) > MAX_MESSAGE_BYTES:
                    logger.warning(f"Binary message exceeded limit ({len(data)} bytes). Closing connection.")
                    await websocket.close(code=1009)
                    break

                now = time.monotonic()
                if stats["last_time"] is not None:
                    gap_ms = (now - stats["last_time"]) * 1000.0
                    if gap_ms > stats["max_gap_ms"]:
                        stats["max_gap_ms"] = gap_ms
                stats["last_time"] = now
                stats["chunks"] += 1
                stats["bytes"] += len(data)

                await orchestrator.handle_binary_frame(data)

            # Handle text JSON control messages
            elif "text" in message and message["text"] is not None:
                text_data = message["text"]
                if len(text_data) > MAX_MESSAGE_BYTES:
                    logger.warning(f"Text message exceeded limit ({len(text_data)} bytes). Closing connection.")
                    await websocket.close(code=1009)
                    break

                await orchestrator.handle_text_message(text_data)

    except WebSocketDisconnect:
        logger.info("Client disconnected normally.")
    except Exception as exc:
        logger.error(f"WebSocket session error: {exc}")
    finally:
        stop_logging.set()
        logger_task.cancel()
        try:
            await logger_task
        except asyncio.CancelledError:
            pass
        await orchestrator.close()
        logger.info("Cleaned up WebSocket call session.")


@app.post("/twilio/voice")
async def twilio_voice_webhook(request: Request) -> Response:
    # Twilio inbound call webhook: returns TwiML that streams the call to /twilio/media.
    form = await request.form()
    to_number = str(form.get("To") or "")
    workspace_param = request.query_params.get("workspace")
    ws_id, ws = resolve_workspace_for_twilio(to_number, workspace_param)
    base = public_base_url() or str(request.base_url).rstrip("/")
    if not ws_id:
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?><Response><Say>'
            "This number is not connected to a receptionist yet. Goodbye."
            "</Say></Response>"
        )
        return Response(content=twiml, media_type="application/xml")
    return Response(content=build_voice_twiml(ws_id, base), media_type="application/xml")


@app.websocket("/twilio/media")
async def twilio_media(websocket: WebSocket) -> None:
    # Twilio Media Streams WebSocket bridged to the workspace's voice session.
    await websocket.accept()
    workspace = websocket.query_params.get("workspace")
    config = _resolve_business_config(workspace)
    voice_settings = load_workspace_voice_settings(workspace) if workspace else {}
    await run_twilio_media_session(websocket, config, voice_settings=voice_settings)
