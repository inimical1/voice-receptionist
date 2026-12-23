"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export type CallState = "idle" | "connecting" | "listening" | "user_speaking" | "thinking" | "agent_speaking";

export type TranscriptLine = {
  id: number;
  role: "user" | "agent" | "system";
  text: string;
  language?: string | null;
};

export type BookedAppointment = {
  service: string;
  start: string;
  id?: string;
};

export type ToolEvent = {
  name: string;
  ok: boolean;
  summary: string;
  result?: string;
};

export type TimingEvent = {
  hangover_ms: number;
  stt_ms: number;
  llm_ms: number;
  tts_first_chunk_ms: number;
  response_ms: number;
};

type CallOptions = {
  /** Workspace id (?workspace=...) */
  workspace?: string;
  /** Demo business context id (?context=...) */
  context?: string;
};

/**
 * The voice backend (FastAPI) runs on port 8000, separate from the Next.js site (3000/3001).
 * Next.js does not proxy WebSocket upgrades, so connect straight to the backend.
 * Override with NEXT_PUBLIC_WS_URL (e.g. wss://api.example.com) when deployed.
 */
function voiceWsUrl(qs: string): string {
  const explicit = process.env.NEXT_PUBLIC_WS_URL;
  const suffix = `/ws/call${qs ? `?${qs}` : ""}`;
  if (explicit) return `${explicit.replace(/\/$/, "")}${suffix}`;
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const backendPort = process.env.NEXT_PUBLIC_BACKEND_PORT || "8000";
  const host = window.location.port === backendPort ? window.location.host : `${window.location.hostname}:${backendPort}`;
  return `${proto}//${host}${suffix}`;
}

function frameRms(buf: ArrayBuffer): number {
  // RMS energy of a 16-bit PCM frame (0..~32767).
  const pcm = new Int16Array(buf);
  let sum = 0;
  for (let i = 0; i < pcm.length; i++) sum += pcm[i] * pcm[i];
  return Math.sqrt(sum / Math.max(1, pcm.length));
}

/**
 * Browser voice call hook: streams 16 kHz PCM over the backend WebSocket (/ws/call),
 * plays returned 16 kHz PCM audio, and surfaces transcripts, tools, timing and bookings.
 */
export function useVoiceCall(opts: CallOptions = {}) {
  const [state, setState] = useState<CallState>("idle");
  const [transcript, setTranscript] = useState<TranscriptLine[]>([]);
  const [bookings, setBookings] = useState<BookedAppointment[]>([]);
  const [tools, setTools] = useState<ToolEvent[]>([]);
  const [lastTiming, setLastTiming] = useState<TimingEvent | null>(null);
  const [handoff, setHandoff] = useState<{ reason: string; message: string; transfer_extension?: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [muted, setMuted] = useState(false);
  const [userLevel, setUserLevel] = useState(0);
  const [agentLevel, setAgentLevel] = useState(0);
  const [elapsed, setElapsed] = useState(0);

  const socketRef = useRef<WebSocket | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const micStreamRef = useRef<MediaStream | null>(null);
  const workletRef = useRef<AudioWorkletNode | null>(null);
  const gainRef = useRef<GainNode | null>(null);
  const nextPlayRef = useRef(0);
  const sourcesRef = useRef<AudioBufferSourceNode[]>([]);
  const mutedRef = useRef(false);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const rafRef = useRef<number | null>(null);
  const idRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const activeRef = useRef(false);

  // Kept in sync synchronously (not only via React state) so the mic gate reacts immediately.
  const stateRef = useRef<CallState>("idle");
  // Barge-in gate: while the receptionist speaks, short noises and speaker echo are ignored.
  // Only ~160 ms of sustained loud speech opens the gate and lets the caller interrupt.
  const bargeLoudFramesRef = useRef(0);
  const bargeOpenRef = useRef(false);
  const pendingFramesRef = useRef<ArrayBuffer[]>([]);
  const silenceFrameRef = useRef<ArrayBuffer | null>(null);

  const resetBargeGate = () => {
    bargeLoudFramesRef.current = 0;
    bargeOpenRef.current = false;
    pendingFramesRef.current = [];
  };

  const handleWorkletFrame = useCallback((raw: ArrayBuffer) => {
    const sock = socketRef.current;
    if (!sock || sock.readyState !== WebSocket.OPEN) return;
    const silent =
      silenceFrameRef.current && silenceFrameRef.current.byteLength === raw.byteLength
        ? silenceFrameRef.current
        : (silenceFrameRef.current = new ArrayBuffer(raw.byteLength));
    if (mutedRef.current) {
      sock.send(silent);
      return;
    }
    if (stateRef.current === "agent_speaking") {
      const rms = frameRms(raw);
      if (bargeOpenRef.current) {
        sock.send(raw);
        if (rms < 600) {
          bargeLoudFramesRef.current -= 1;
          if (bargeLoudFramesRef.current <= -12) resetBargeGate();
        } else {
          bargeLoudFramesRef.current = 0;
        }
        return;
      }
      if (rms >= 1600) {
        bargeLoudFramesRef.current += 1;
        pendingFramesRef.current.push(raw);
        if (pendingFramesRef.current.length > 10) pendingFramesRef.current.shift();
        if (bargeLoudFramesRef.current >= 8) {
          // Sustained speech (~160 ms): flush the buffered speech and let Gemini hear the caller.
          bargeOpenRef.current = true;
          bargeLoudFramesRef.current = 0;
          const pending = pendingFramesRef.current;
          pendingFramesRef.current = [];
          for (const f of pending) sock.send(f);
          return;
        }
      } else {
        bargeLoudFramesRef.current = 0;
        pendingFramesRef.current = [];
      }
      sock.send(silent);
      return;
    }
    resetBargeGate();
    sock.send(raw);
  }, []);

  useEffect(() => {
    mutedRef.current = muted;
    if (workletRef.current) {
      workletRef.current.port.onmessage = (ev) => handleWorkletFrame(ev.data as ArrayBuffer);
    }
  }, [muted, handleWorkletFrame]);

  const stopTimer = useCallback(() => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const stopMeter = useCallback(() => {
    if (rafRef.current) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  const interruptAudio = useCallback(() => {
    sourcesRef.current.forEach((s) => {
      try {
        s.stop();
        s.disconnect();
      } catch {
        /* already stopped */
      }
    });
    sourcesRef.current = [];
    nextPlayRef.current = 0;
    setAgentLevel(0);
  }, []);

  const teardown = useCallback(() => {
    activeRef.current = false;
    interruptAudio();
    stopMeter();
    stopTimer();

    const sock = socketRef.current;
    if (sock) {
      sock.onclose = null;
      sock.onerror = null;
      sock.onmessage = null;
      try {
        sock.close();
      } catch {
        /* noop */
      }
      socketRef.current = null;
    }
    if (micStreamRef.current) {
      micStreamRef.current.getTracks().forEach((t) => t.stop());
      micStreamRef.current = null;
    }
    if (workletRef.current) {
      try {
        workletRef.current.disconnect();
      } catch {
        /* noop */
      }
      workletRef.current = null;
    }
    if (audioCtxRef.current && audioCtxRef.current.state !== "closed") {
      audioCtxRef.current.close().catch(() => {});
    }
    audioCtxRef.current = null;
    gainRef.current = null;
    analyserRef.current = null;
    setUserLevel(0);
    setAgentLevel(0);
    stateRef.current = "idle";
    resetBargeGate();
    setState("idle");
  }, [interruptAudio, stopMeter, stopTimer]);

  const playPcm = useCallback((pcm: Int16Array) => {
    const ctx = audioCtxRef.current;
    if (!ctx || ctx.state === "closed" || pcm.length === 0) return;
    const float = new Float32Array(pcm.length);
    for (let i = 0; i < pcm.length; i++) float[i] = pcm[i] / 32768;
    const buffer = ctx.createBuffer(1, float.length, 16000);
    buffer.copyToChannel(float, 0);
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    if (!gainRef.current) {
      const g = ctx.createGain();
      g.gain.value = 1;
      g.connect(ctx.destination);
      gainRef.current = g;
    }
    src.connect(gainRef.current);
    const now = ctx.currentTime;
    if (nextPlayRef.current < now) nextPlayRef.current = now + 0.04;
    src.start(nextPlayRef.current);
    nextPlayRef.current += buffer.duration;
    sourcesRef.current.push(src);
    src.onended = () => {
      sourcesRef.current = sourcesRef.current.filter((s) => s !== src);
    };
    // Light agent level pulse while audio is playing
    setAgentLevel((l) => Math.min(1, l + 0.35));
  }, []);

  const start = useCallback(async () => {
    if (activeRef.current) return;
    setError(null);
    setTranscript([]);
    setBookings([]);
    setTools([]);
    setHandoff(null);
    setLastTiming(null);
    setElapsed(0);
    setState("connecting");
    activeRef.current = true;

    try {
      const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      const ctx = new Ctx();
      audioCtxRef.current = ctx;
      if (ctx.state === "suspended") await ctx.resume();

      await ctx.audioWorklet.addModule("/worklet.js");

      let stream: MediaStream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        });
      } catch {
        throw new Error("Microphone permission denied. Allow microphone access to talk with the receptionist.");
      }
      micStreamRef.current = stream;

      const micSource = ctx.createMediaStreamSource(stream);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 256;
      micSource.connect(analyser);
      analyserRef.current = analyser;

      const worklet = new AudioWorkletNode(ctx, "audio-recorder-processor");
      micSource.connect(worklet);
      // Keep the worklet pulled by the audio graph without playing the mic back.
      const silentSink = ctx.createGain();
      silentSink.gain.value = 0;
      worklet.connect(silentSink);
      silentSink.connect(ctx.destination);
      workletRef.current = worklet;

      const params = new URLSearchParams();
      if (opts.workspace) params.set("workspace", opts.workspace);
      if (opts.context) params.set("context", opts.context);
      const qs = params.toString();
      const ws = new WebSocket(voiceWsUrl(qs));
      ws.binaryType = "arraybuffer";
      socketRef.current = ws;

      // Fail fast if the voice backend is unreachable instead of hanging on "Connecting…".
      const connectTimeout = setTimeout(() => {
        if (ws.readyState === WebSocket.CONNECTING) {
          try {
            ws.close();
          } catch {
            /* noop */
          }
          activeRef.current = false;
          teardown();
          setError(
            `Could not reach the voice server at ${voiceWsUrl("")}. Make sure the backend is running on port 8000.`
          );
        }
      }, 10000);

      ws.onopen = () => {
        clearTimeout(connectTimeout);
        stateRef.current = "listening";
        setState("listening");
        worklet.port.onmessage = (ev) => handleWorkletFrame(ev.data as ArrayBuffer);
        timerRef.current = setInterval(() => setElapsed((e) => e + 1), 1000);
      };

      ws.onmessage = (ev) => {
        if (ev.data instanceof ArrayBuffer) {
          playPcm(new Int16Array(ev.data));
          return;
        }
        if (typeof ev.data !== "string") return;
        try {
          const data = JSON.parse(ev.data);
          if (data.type === "state") {
            stateRef.current = data.state;
            if (data.state !== "agent_speaking") resetBargeGate();
            setState(data.state);
            if (data.state === "agent_speaking") setAgentLevel(0.6);
            if (data.state === "listening") setAgentLevel(0);
          } else if (data.type === "transcript") {
            setTranscript((prev) => [
              ...prev,
              { id: ++idRef.current, role: data.role === "user" ? "user" : "agent", text: data.text, language: data.language },
            ]);
          } else if (data.type === "tool") {
            const tool: ToolEvent = { name: data.name, ok: data.ok, summary: data.summary, result: data.result };
            setTools((prev) => [...prev, tool]);
            if (data.name === "book" && data.ok) {
              let parsed: Record<string, unknown> = {};
              try {
                parsed = JSON.parse(data.result || "{}");
              } catch {
                /* ignore */
              }
              setBookings((prev) => [
                ...prev,
                { service: String(parsed.service || "Appointment"), start: String(parsed.start || ""), id: parsed.appointment_id ? `#${parsed.appointment_id}` : undefined },
              ]);
            }
          } else if (data.type === "timing") {
            setLastTiming(data as TimingEvent);
          } else if (data.type === "barge_in" || data.type === "interrupt") {
            interruptAudio();
          } else if (data.type === "handoff") {
            setHandoff({ reason: data.reason || "", message: data.message || "", transfer_extension: data.transfer_extension });
          } else if (data.type === "error") {
            setError(data.message || "Connection error");
          }
        } catch {
          /* ignore malformed */
        }
      };

      ws.onerror = () => {
        clearTimeout(connectTimeout);
        if (activeRef.current) setError("Could not reach the voice server. Make sure the backend is running.");
      };

      ws.onclose = () => {
        clearTimeout(connectTimeout);
        if (activeRef.current) {
          activeRef.current = false;
          teardown();
          setError((prev) => prev || "Call ended.");
        }
      };

      // Mic level meter
      const dataArray = new Uint8Array(analyser.frequencyBinCount);
      const tick = () => {
        if (!analyserRef.current) return;
        analyserRef.current.getByteFrequencyData(dataArray);
        let sum = 0;
        for (let i = 0; i < dataArray.length; i++) sum += dataArray[i];
        setUserLevel(Math.min(1, sum / dataArray.length / 90));
        setAgentLevel((l) => Math.max(0, l * 0.92));
        rafRef.current = requestAnimationFrame(tick);
      };
      tick();
    } catch (err) {
      activeRef.current = false;
      teardown();
      setError(err instanceof Error ? err.message : "Could not start the call.");
    }
  }, [handleWorkletFrame, interruptAudio, opts.context, opts.workspace, playPcm, teardown]);

  const end = useCallback(() => {
    activeRef.current = false;
    teardown();
  }, [teardown]);

  useEffect(() => () => teardown(), [teardown]);

  return {
    state,
    transcript,
    bookings,
    tools,
    lastTiming,
    handoff,
    error,
    muted,
    setMuted,
    userLevel,
    agentLevel,
    elapsed,
    start,
    end,
    clearError: () => setError(null),
  };
}
