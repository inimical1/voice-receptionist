"""LiveKit WebRTC transport service for voice receptionist.

Handles access token generation, room connection, audio track streaming,
and data channel messaging between LiveKit SFU and CallOrchestrator.
"""

import asyncio
import json
import logging
import os
from typing import Any, Optional

import livekit.api as lk_api
import livekit.rtc as lk_rtc
import numpy as np

from receptionist.config import BusinessConfig
from receptionist.session_factory import create_call_session

logger = logging.getLogger("receptionist.livekit")

LIVEKIT_URL = os.environ.get("LIVEKIT_URL", "ws://127.0.0.1:7880")
LIVEKIT_API_KEY = os.environ.get("LIVEKIT_API_KEY", "devkey")
LIVEKIT_API_SECRET = os.environ.get("LIVEKIT_API_SECRET", "secret")
DEFAULT_ROOM_NAME = "salon-room"
FRAME_BYTES_20MS = 640  # 20ms of 16kHz 16-bit mono PCM


def create_caller_token(
    room_name: str = DEFAULT_ROOM_NAME,
    caller_identity: str = "caller-user",
    caller_name: str = "Caller",
    api_key: str = LIVEKIT_API_KEY,
    api_secret: str = LIVEKIT_API_SECRET,
) -> str:
    """Generates an access token JWT for a caller to join the LiveKit room."""
    return (
        lk_api.AccessToken(api_key, api_secret)
        .with_identity(caller_identity)
        .with_name(caller_name)
        .with_grants(lk_api.VideoGrants(room_join=True, room=room_name))
        .to_jwt()
    )


def create_agent_token(
    room_name: str = DEFAULT_ROOM_NAME,
    agent_identity: str = "agent-samantha",
    agent_name: str = "Samantha (Receptionist)",
    api_key: str = LIVEKIT_API_KEY,
    api_secret: str = LIVEKIT_API_SECRET,
) -> str:
    """Generates an access token JWT for the receptionist agent to join the room."""
    return (
        lk_api.AccessToken(api_key, api_secret)
        .with_identity(agent_identity)
        .with_name(agent_name)
        .with_grants(lk_api.VideoGrants(room_join=True, room=room_name))
        .to_jwt()
    )


class LiveKitTransportAdapter:
    """Adapts CallOrchestrator output methods to a LiveKitCallSession."""

    def __init__(self, session: "LiveKitCallSession") -> None:
        self.session = session

    async def send_json(self, data: dict[str, Any]) -> None:
        """Sends data channel event and handles audio queue clearing on barge-in."""
        if data.get("type") == "interrupt" and self.session.audio_source:
            self.session.audio_source.clear_queue()
        await self.session._broadcast_event(data)

    async def send_bytes(self, data: bytes) -> None:
        """Streams synthesized TTS audio chunk to the LiveKit audio track."""
        await self.session._send_audio_chunk(data)


class LiveKitCallSession:
    """Manages an active LiveKit room session for the receptionist voice agent."""

    def __init__(
        self,
        room_name: str = DEFAULT_ROOM_NAME,
        url: str = LIVEKIT_URL,
        api_key: str = LIVEKIT_API_KEY,
        api_secret: str = LIVEKIT_API_SECRET,
        config: Optional[BusinessConfig] = None,
        voice_settings: Optional[dict[str, Any]] = None,
    ) -> None:
        self.room_name = room_name
        self.url = url
        self.api_key = api_key
        self.api_secret = api_secret
        self.config = config
        self.room: Optional[lk_rtc.Room] = None
        self.audio_source: Optional[lk_rtc.AudioSource] = None
        self.audio_track: Optional[lk_rtc.LocalAudioTrack] = None
        self.orchestrator: Optional[Any] = None
        self._audio_stream_task: Optional[asyncio.Task] = None
        self._is_active = False

        if config is not None:
            transport = LiveKitTransportAdapter(self)
            self.orchestrator = create_call_session(
                transport,
                config,
                transport_name="livekit",
                voice_settings=voice_settings,
            )

    async def _broadcast_event(self, event_data: dict[str, Any]) -> None:
        """Publishes JSON event data across the LiveKit room data channel."""
        if self.room and self.room.isconnected and self._is_active:
            try:
                payload = json.dumps(event_data)
                await self.room.local_participant.publish_data(payload, reliable=True)
            except Exception as e:
                logger.warning(f"Failed to publish data channel event: {e}")

    async def _send_audio_chunk(self, pcm_chunk: bytes) -> None:
        """Feeds synthesized 16kHz PCM audio frames into the LiveKit audio source."""
        if not self.audio_source or not self._is_active or len(pcm_chunk) < 2:
            return

        try:
            samples_per_channel = len(pcm_chunk) // 2
            frame = lk_rtc.AudioFrame.create(16000, 1, samples_per_channel)
            np.copyto(
                np.frombuffer(frame.data, dtype=np.int16),
                np.frombuffer(pcm_chunk, dtype=np.int16),
            )
            await self.audio_source.capture_frame(frame)
        except Exception as e:
            logger.warning(f"Failed to capture audio frame into LiveKit: {e}")

    async def _process_remote_audio_stream(self, track: lk_rtc.Track) -> None:
        """Reads audio frames from the caller track, slices to 20ms chunks, and routes to VAD."""
        logger.info(f"Subscribed to caller audio track: {track.sid}. Processing 16kHz stream.")
        buffer = bytearray()
        try:
            audio_stream = lk_rtc.AudioStream(track, sample_rate=16000, num_channels=1)
            async for event in audio_stream:
                if not self._is_active or not self.orchestrator:
                    break
                buffer.extend(event.frame.data.tobytes())
                while len(buffer) >= FRAME_BYTES_20MS:
                    chunk = bytes(buffer[:FRAME_BYTES_20MS])
                    del buffer[:FRAME_BYTES_20MS]
                    await self.orchestrator.handle_binary_frame(chunk)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Error in remote audio stream processing: {e}")
        finally:
            logger.info("Remote audio stream completed.")

    async def start(self) -> None:
        """Connects the receptionist agent to the LiveKit room and publishes audio track."""
        if self._is_active:
            return

        token = create_agent_token(
            room_name=self.room_name,
            api_key=self.api_key,
            api_secret=self.api_secret,
        )

        self.room = lk_rtc.Room()
        self._is_active = True

        # 16kHz mono audio source
        self.audio_source = lk_rtc.AudioSource(16000, 1)
        self.audio_track = lk_rtc.LocalAudioTrack.create_audio_track("agent-audio", self.audio_source)

        @self.room.on("track_subscribed")
        def on_track_subscribed(track: lk_rtc.Track, publication: Any, participant: lk_rtc.RemoteParticipant):
            if track.kind == lk_rtc.TrackKind.KIND_AUDIO and participant.identity != "agent-samantha":
                if self._audio_stream_task and not self._audio_stream_task.done():
                    self._audio_stream_task.cancel()
                self._audio_stream_task = asyncio.create_task(self._process_remote_audio_stream(track))

        @self.room.on("participant_disconnected")
        def on_participant_disconnected(participant: lk_rtc.RemoteParticipant):
            logger.info(f"Participant disconnected from LiveKit room: {participant.identity}")
            # Only stop the agent once every remote caller has left the room.
            room = self.room
            if room is not None:
                remaining = [p for p in room.remote_participants.values() if p.identity != "agent-samantha"]
                if remaining:
                    logger.info(f"{len(remaining)} caller(s) still in room; keeping agent session alive.")
                    return
            if self._audio_stream_task and not self._audio_stream_task.done():
                self._audio_stream_task.cancel()
            asyncio.create_task(self.stop())

        @self.room.on("data_received")
        def on_data_received(data_packet: lk_rtc.DataPacket):
            try:
                text_msg = data_packet.data.decode("utf-8")
                if self.orchestrator:
                    asyncio.create_task(self.orchestrator.handle_text_message(text_msg))
            except Exception as e:
                logger.warning(f"Failed to process incoming data packet: {e}")

        room_options = lk_rtc.RoomOptions(
            auto_subscribe=True,
            dynacast=False,
            single_peer_connection=False,
        )
        await self.room.connect(self.url, token, options=room_options)
        pub_options = lk_rtc.TrackPublishOptions(
            source=lk_rtc.TrackSource.SOURCE_MICROPHONE,
            dtx=True,
        )
        await self.room.local_participant.publish_track(self.audio_track, pub_options)
        if self.orchestrator:
            asyncio.create_task(self.orchestrator.warm_up())
        logger.info(f"Agent connected to LiveKit room '{self.room_name}' as 'agent-samantha'.")

    async def stop(self) -> None:
        """Disconnects the agent from the LiveKit room and cleans up resources."""
        self._is_active = False
        _active_sessions.pop(self.room_name, None)

        if self._audio_stream_task and not self._audio_stream_task.done():
            self._audio_stream_task.cancel()
            self._audio_stream_task = None

        if self.audio_source:
            self.audio_source.clear_queue()
            self.audio_source = None

        if self.orchestrator:
            await self.orchestrator.close()
            self.orchestrator = None

        if self.room:
            try:
                await self.room.disconnect()
            except Exception as e:
                logger.warning(f"Error disconnecting room: {e}")
            self.room = None

        logger.info(f"Agent disconnected from LiveKit room '{self.room_name}'.")


_active_sessions: dict[str, LiveKitCallSession] = {}


async def get_or_create_session(
    room_name: str = DEFAULT_ROOM_NAME,
    config: Optional[BusinessConfig] = None,
    voice_settings: Optional[dict[str, Any]] = None,
) -> LiveKitCallSession:
    """Returns an active LiveKitCallSession for room_name, creating and starting it if needed."""
    session = _active_sessions.get(room_name)
    if session is None or not session._is_active or session.room is None or not session.room.isconnected:
        session = LiveKitCallSession(room_name=room_name, config=config, voice_settings=voice_settings)
        await session.start()
        _active_sessions[room_name] = session
    return session
