// Voice Receptionist client supporting LiveKit WebRTC and WebSocket transports.

(function () {
  "use strict";

  // Optional owner workspace slug (?workspace=<id>) for custom business receptionists
  const activeWorkspace = new URLSearchParams(window.location.search).get("workspace") || "";

  // DOM Elements
  const brandTitleEl = document.getElementById("brand-title");
  const businessTypeBadgeEl = document.getElementById("business-type-badge");
  const businessHoursEl = document.getElementById("business-hours");
  const businessServicesEl = document.getElementById("business-services");
  const statusPillEl = document.getElementById("status-pill");
  const statusLabelEl = document.getElementById("status-label");
  const callBtn = document.getElementById("btn-call");
  const callBtnText = document.getElementById("btn-call-text");
  const meterFill = document.getElementById("meter-fill");
  const transcriptStream = document.getElementById("transcript-stream");
  const errorBanner = document.getElementById("error-banner");
  const errorMessageEl = document.getElementById("error-message");
  const retryBtn = document.getElementById("btn-retry");
  const livekitAudioEl = document.getElementById("livekit-audio");

  // Developer Controls
  const transportSelect = document.getElementById("transport-select");
  const loopbackCheckbox = document.getElementById("loopback-toggle");
  const rttDisplay = document.getElementById("val-rtt");
  const chunksDisplay = document.getElementById("val-chunks");
  const bargeInDisplay = document.getElementById("val-barge-in");

  // Latency Panel Elements
  const valResponseMs = document.getElementById("val-response-ms");
  const valP50 = document.getElementById("val-p50");
  const valP95 = document.getElementById("val-p95");
  const valTurnsCount = document.getElementById("val-turns-count");
  const btnCopyTimings = document.getElementById("btn-copy-timings");
  const barHangover = document.getElementById("bar-hangover");
  const barStt = document.getElementById("bar-stt");
  const barLlm = document.getElementById("bar-llm");
  const barTts = document.getElementById("bar-tts");
  const lblHangover = document.getElementById("lbl-hangover");
  const lblStt = document.getElementById("lbl-stt");
  const lblLlm = document.getElementById("lbl-llm");
  const lblTts = document.getElementById("lbl-tts");

  // In-memory timing history (up to last 20 turns)
  let timingHistory = [];

  // Active Call State
  let isCallActive = false;
  let activeTransport = "livekit";
  let audioContext = null;
  let micStream = null;
  let workletNode = null;
  let analyserNode = null;
  let animationFrameId = null;
  let thinkingBubbleEl = null;
  let lastAgentBubbleEl = null;

  // WebSocket Transport State
  let socket = null;
  let activeSources = [];
  let wsGainNode = null;
  let nextPlayTime = 0;
  let pingInterval = null;
  let statsInterval = null;
  let chunksThisSecond = 0;

  // LiveKit WebRTC Transport State
  let livekitRoom = null;
  let localLivekitTrack = null;

  // State Labels and CSS Classes
  const STATE_CONFIG = {
    idle: { label: "Disconnected", class: "state-idle" },
    listening: { label: "Listening", class: "state-listening" },
    user_speaking: { label: "Caller Speaking", class: "state-user_speaking" },
    thinking: { label: "Thinking...", class: "state-thinking" },
    agent_speaking: { label: "Agent Speaking", class: "state-agent_speaking" },
  };

  // Helper: Safely create a text element with given tag and class
  function createTextEl(tag, text, className) {
    // Instantiates an element with escaped text content to prevent XSS.
    const el = document.createElement(tag);
    if (className) el.className = className;
    el.textContent = text;
    return el;
  }

  // Remove Empty State Placeholder if Present
  function clearEmptyTranscript() {
    // Clears the initial empty state placeholder when the first message arrives.
    const placeholder = document.getElementById("empty-transcript");
    if (placeholder && placeholder.parentNode) {
      placeholder.parentNode.removeChild(placeholder);
    }
  }

  // Load Business Details from Public API (supports ?workspace=<id>)
  async function loadBusinessInfo() {
    // Queries GET /api/business to populate operating hours, service catalog, and branding.
    try {
      const apiUrl = activeWorkspace
        ? `/api/business?workspace=${encodeURIComponent(activeWorkspace)}`
        : "/api/business";
      const res = await fetch(apiUrl);
      if (!res.ok) throw new Error("Failed to load business info");
      const data = await res.json();

      if (data.name) {
        if (brandTitleEl) brandTitleEl.textContent = data.name;
        const navLogo = document.getElementById("nav-brand-name");
        if (navLogo) navLogo.textContent = data.name;
        const heroBiz = document.getElementById("active-business-label");
        if (heroBiz) heroBiz.textContent = `${data.name}${data.type ? ` (${data.type})` : ""}`;
        document.title = `${data.name} — AI Voice Receptionist`;
      }
      if (data.type && businessTypeBadgeEl) {
        businessTypeBadgeEl.textContent = data.type;
      }

      // Populate hours
      if (data.hours && businessHoursEl) {
        businessHoursEl.innerHTML = "";
        for (const [days, range] of Object.entries(data.hours)) {
          const row = document.createElement("div");
          row.className = "hours-row";
          row.appendChild(createTextEl("span", days.replace("-", " – "), "days"));
          row.appendChild(createTextEl("span", range, "time"));
          businessHoursEl.appendChild(row);
        }
      }

      // Populate services
      if (Array.isArray(data.services) && businessServicesEl) {
        businessServicesEl.innerHTML = "";
        data.services.forEach((s) => {
          const item = document.createElement("div");
          item.className = "service-item";

          const meta = document.createElement("div");
          meta.className = "service-meta";
          meta.appendChild(createTextEl("span", s.name, "service-name"));
          meta.appendChild(createTextEl("span", `${s.duration_minutes} min`, "service-duration"));

          const price = createTextEl("span", `₹${s.price}`, "service-price");
          item.appendChild(meta);
          item.appendChild(price);
          businessServicesEl.appendChild(item);
        });
      }
    } catch (err) {
      console.warn("Could not load /api/business info, using fallback catalog:", err);
      if (businessHoursEl && (!businessHoursEl.children.length || businessHoursEl.textContent.includes("Loading"))) {
        businessHoursEl.innerHTML = "";
        const fallbackHours = { "Mon-Sat": "09:00 - 20:00", "Sun": "10:00 - 18:00" };
        for (const [days, range] of Object.entries(fallbackHours)) {
          const row = document.createElement("div");
          row.className = "hours-row";
          row.appendChild(createTextEl("span", days.replace("-", " – "), "days"));
          row.appendChild(createTextEl("span", range, "time"));
          businessHoursEl.appendChild(row);
        }
      }
      if (businessServicesEl && (!businessServicesEl.children.length || businessServicesEl.textContent.includes("Loading"))) {
        businessServicesEl.innerHTML = "";
        const fallbackServices = [
          { name: "Haircut", duration_minutes: 30, price: 500 },
          { name: "Facial", duration_minutes: 45, price: 1200 },
          { name: "Hair Coloring", duration_minutes: 60, price: 2000 },
        ];
        fallbackServices.forEach((s) => {
          const item = document.createElement("div");
          item.className = "service-item";
          const meta = document.createElement("div");
          meta.className = "service-meta";
          meta.appendChild(createTextEl("span", s.name, "service-name"));
          meta.appendChild(createTextEl("span", `${s.duration_minutes} min`, "service-duration"));
          const price = createTextEl("span", `₹${s.price}`, "service-price");
          item.appendChild(meta);
          item.appendChild(price);
          businessServicesEl.appendChild(item);
        });
      }
    }
  }

  // Set Connection / Agent State
  function setAgentState(stateKey) {
    // Updates UI status pill text, styling, and thinking indicator based on server state.
    const conf = STATE_CONFIG[stateKey] || STATE_CONFIG.idle;
    statusPillEl.className = `status-pill ${conf.class}`;
    statusLabelEl.textContent = conf.label;

    if (stateKey === "thinking") {
      showThinkingIndicator();
    } else {
      removeThinkingIndicator();
    }
  }

  // Thinking Bubble Indicator
  function showThinkingIndicator() {
    // Displays an animated three-dot thinking indicator in the chat stream.
    clearEmptyTranscript();
    if (thinkingBubbleEl) return;
    thinkingBubbleEl = document.createElement("div");
    thinkingBubbleEl.className = "thinking-bubble";
    for (let i = 0; i < 3; i++) {
      const dot = document.createElement("span");
      dot.className = "thinking-dot";
      thinkingBubbleEl.appendChild(dot);
    }
    transcriptStream.appendChild(thinkingBubbleEl);
    scrollTranscriptToBottom();
  }

  function removeThinkingIndicator() {
    // Removes the animated thinking bubble when the agent begins speaking or resumes.
    if (thinkingBubbleEl && thinkingBubbleEl.parentNode) {
      thinkingBubbleEl.parentNode.removeChild(thinkingBubbleEl);
    }
    thinkingBubbleEl = null;
  }

  // Transcript Insertion (XSS Safe)
  function appendTranscriptBubble(role, text, language) {
    // Appends an escaped chat bubble for the caller or agent to the transcript stream.
    clearEmptyTranscript();
    removeThinkingIndicator();

    const row = document.createElement("div");
    row.className = `chat-row ${role === "user" ? "user" : "agent"}`;

    const bubble = document.createElement("div");
    bubble.className = "chat-bubble";
    bubble.appendChild(document.createTextNode(text));
    row.appendChild(bubble);

    // Meta row (language badge)
    if (language) {
      const meta = document.createElement("div");
      meta.className = "bubble-meta";
      meta.appendChild(createTextEl("span", language, "lang-badge"));
      row.appendChild(meta);
    }

    if (role === "agent" || role === "assistant") {
      lastAgentBubbleEl = bubble;
    }

    transcriptStream.appendChild(row);
    scrollTranscriptToBottom();
  }

  // Tool Chip Insertion
  function appendToolChip(name, ok, summary) {
    // Appends a summary chip for tool executions within the chat stream.
    clearEmptyTranscript();
    const chip = document.createElement("div");
    chip.className = `tool-chip ${ok ? "tool-success" : "tool-failure"}`;

    const icon = document.createElement("span");
    icon.textContent = ok ? "✓" : "✕";
    chip.appendChild(icon);

    chip.appendChild(document.createTextNode(summary));
    transcriptStream.appendChild(chip);

    // If a booking succeeded, append a confirmation card
    if (name === "book" && ok) {
      appendConfirmationCard(summary);
    }

    scrollTranscriptToBottom();
  }

  // Handoff Notice (human transfer requested by receptionist)
  function appendHandoffNotice(data) {
    // Renders a visible notice when the agent hands the caller off to a human team member.
    clearEmptyTranscript();
    const card = document.createElement("div");
    card.className = "handoff-card";
    card.setAttribute("role", "status");
    card.appendChild(createTextEl("strong", "Connecting you to the team"));
    if (data.reason) {
      card.appendChild(createTextEl("div", `Reason: ${data.reason}`, "handoff-reason"));
    }
    if (data.message) {
      card.appendChild(createTextEl("div", data.message, "handoff-message"));
    }
    if (data.transfer_extension) {
      card.appendChild(createTextEl("div", `Transfer extension: ${data.transfer_extension}`, "handoff-ext"));
    }
    transcriptStream.appendChild(card);
    scrollTranscriptToBottom();
  }

  // Booking Confirmation Card
  function appendConfirmationCard(summary) {
    // Renders an appointment confirmation card when booking completes successfully.
    const card = document.createElement("div");
    card.className = "confirmation-card";

    const header = document.createElement("div");
    header.className = "confirmation-header";
    header.appendChild(document.createTextNode("🎉 Appointment Confirmed"));
    card.appendChild(header);

    const desc = document.createElement("div");
    desc.className = "confirmation-details";
    desc.appendChild(document.createTextNode(summary));
    card.appendChild(desc);

    transcriptStream.appendChild(card);
  }

  // Latency & Percentiles Telemetry
  function calculatePercentile(values, percentile) {
    // Computes nearest-rank percentile value across numerical array.
    if (!values || values.length === 0) return 0;
    const sorted = [...values].sort((a, b) => a - b);
    const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil((percentile / 100) * sorted.length) - 1));
    return Math.round(sorted[idx]);
  }

  function handleTimingEvent(data) {
    // Renders stacked latency bar, hero response time, and updates p50/p95 telemetry.
    const responseMs = data.response_ms || 0;
    if (valResponseMs) valResponseMs.textContent = Math.round(responseMs);

    const hangover = data.hangover_ms || 0;
    const stt = data.stt_ms || 0;
    const llm = data.llm_ms || 0;
    const tts = data.tts_first_chunk_ms || 0;
    const sum = hangover + stt + llm + tts;

    if (sum > 0) {
      if (barHangover) barHangover.style.width = `${(hangover / sum) * 100}%`;
      if (barStt) barStt.style.width = `${(stt / sum) * 100}%`;
      if (barLlm) barLlm.style.width = `${(llm / sum) * 100}%`;
      if (barTts) barTts.style.width = `${(tts / sum) * 100}%`;
    }

    if (lblHangover) lblHangover.textContent = `${Math.round(hangover)}ms`;
    if (lblStt) lblStt.textContent = `${Math.round(stt)}ms`;
    if (lblLlm) lblLlm.textContent = `${Math.round(llm)}ms`;
    if (lblTts) lblTts.textContent = `${Math.round(tts)}ms`;

    timingHistory.push({
      turn: timingHistory.length + 1,
      hangover_ms: hangover,
      stt_ms: stt,
      llm_ms: llm,
      tts_first_chunk_ms: tts,
      response_ms: responseMs,
    });
    if (timingHistory.length > 20) {
      timingHistory.shift();
    }

    const responses = timingHistory.map((t) => t.response_ms);
    if (valP50) valP50.textContent = `${calculatePercentile(responses, 50)} ms`;
    if (valP95) valP95.textContent = `${calculatePercentile(responses, 95)} ms`;
    if (valTurnsCount) valTurnsCount.textContent = timingHistory.length;
  }

  function copyTimingsAsCSV() {
    // Formats the recorded timing history into CSV text and writes to clipboard.
    if (timingHistory.length === 0) {
      if (btnCopyTimings) {
        btnCopyTimings.textContent = "No turns yet";
        setTimeout(() => {
          btnCopyTimings.textContent = "📋 Copy CSV";
        }, 1500);
      }
      return;
    }
    const header = "turn,hangover_ms,stt_ms,llm_ms,tts_first_chunk_ms,response_ms";
    const rows = timingHistory.map(
      (t) => `${t.turn},${t.hangover_ms},${t.stt_ms},${t.llm_ms},${t.tts_first_chunk_ms},${t.response_ms}`
    );
    const csvContent = [header, ...rows].join("\n");
    navigator.clipboard.writeText(csvContent).then(() => {
      if (btnCopyTimings) {
        btnCopyTimings.classList.add("copied");
        btnCopyTimings.textContent = "✓ Copied!";
        setTimeout(() => {
          btnCopyTimings.classList.remove("copied");
          btnCopyTimings.textContent = "📋 Copy CSV";
        }, 2000);
      }
    }).catch((err) => {
      console.warn("Clipboard copy failed:", err);
    });
  }

  // Adjusts agent playback gain for ducking/unducking on both LiveKit and WebSocket.
  function setAgentVolume(level) {
    const agentEl = document.getElementById("livekit-agent-audio");
    if (agentEl) agentEl.volume = level;
    if (livekitAudioEl) livekitAudioEl.volume = level;
    if (wsGainNode && audioContext && audioContext.state !== "closed") {
      wsGainNode.gain.setValueAtTime(level, audioContext.currentTime);
    }
  }

  // Interrupt Audio (Barge-In)
  function interruptAudio() {
    // Silences audio immediately, restores volume, and marks in-flight agent bubbles as interrupted.
    setAgentVolume(1.0);
    activeSources.forEach((src) => {
      try {
        src.stop();
        src.disconnect();
      } catch (e) {}
    });
    activeSources = [];
    nextPlayTime = 0;

    const agentEl = document.getElementById("livekit-agent-audio");
    if (agentEl) {
      agentEl.pause();
      agentEl.currentTime = 0;
    }
    if (livekitAudioEl) {
      livekitAudioEl.pause();
      livekitAudioEl.currentTime = 0;
    }

    if (lastAgentBubbleEl && !lastAgentBubbleEl.classList.contains("interrupted")) {
      lastAgentBubbleEl.classList.add("interrupted");
      const badge = createTextEl("span", " [Interrupted]", "interrupted-badge");
      lastAgentBubbleEl.appendChild(badge);
    }
    setAgentState("user_speaking");
  }

  // Mic Level Meter
  function startVolumeMeter() {
    // Continuously samples frequency data from the microphone to animate the meter bar.
    if (!analyserNode) return;
    const dataArray = new Uint8Array(analyserNode.frequencyBinCount);

    function update() {
      if (!analyserNode) return;
      analyserNode.getByteFrequencyData(dataArray);
      let sum = 0;
      for (let i = 0; i < dataArray.length; i++) sum += dataArray[i];
      const avg = sum / dataArray.length;
      const percent = Math.min(100, Math.round((avg / 128) * 100));
      meterFill.style.width = percent + "%";
      animationFrameId = requestAnimationFrame(update);
    }
    update();
  }

  function scrollTranscriptToBottom() {
    // Scrolls the transcript container to the latest message.
    transcriptStream.scrollTop = transcriptStream.scrollHeight;
  }

  function showError(msg) {
    // Displays the friendly error banner with a custom message.
    errorMessageEl.textContent = msg;
    errorBanner.classList.add("visible");
  }

  function clearError() {
    // Dismisses the active error alert banner.
    errorBanner.classList.remove("visible");
    errorMessageEl.textContent = "";
  }

  // Audio Playback Streamer for WebSocket
  function playAudioChunk(pcm16) {
    // Schedules received 16kHz linear PCM frames onto the browser AudioContext timeline.
    if (!audioContext || audioContext.state === "closed") return;

    const float32 = new Float32Array(pcm16.length);
    for (let i = 0; i < pcm16.length; i++) {
      float32[i] = pcm16[i] / 32768.0;
    }

    const buffer = audioContext.createBuffer(1, float32.length, 16000);
    buffer.copyToChannel(float32, 0);

    const source = audioContext.createBufferSource();
    source.buffer = buffer;
    if (!wsGainNode) {
      wsGainNode = audioContext.createGain();
      wsGainNode.gain.value = 1.0;
      wsGainNode.connect(audioContext.destination);
    }
    source.connect(wsGainNode);

    const now = audioContext.currentTime;
    if (nextPlayTime < now) {
      nextPlayTime = now + 0.04;
    }
    source.start(nextPlayTime);
    nextPlayTime += buffer.duration;

    activeSources.push(source);
    source.onended = () => {
      activeSources = activeSources.filter((s) => s !== source);
    };
  }

  // --- LiveKit WebRTC Call Implementation ---
  async function startLiveKitCall() {
    // Connects to LiveKit SFU via WebRTC and handles media tracks & data channel.
    activeTransport = "livekit";
    clearError();
    callBtn.disabled = true;
    callBtnText.textContent = "Connecting (WebRTC)...";

    try {
      const tokenUrl = activeWorkspace
        ? `/api/livekit/token?name=Caller&workspace=${encodeURIComponent(activeWorkspace)}`
        : "/api/livekit/token?name=Caller";
      const res = await fetch(tokenUrl);
      if (!res.ok) throw new Error("Failed to obtain LiveKit room token");
      const tokenData = await res.json();

      if (!window.LivekitClient) {
        throw new Error("LivekitClient library not loaded. Check livekit-client.min.js.");
      }

      livekitRoom = new window.LivekitClient.Room({
        adaptiveStream: true,
        dynacast: true,
      });

      // Handle remote audio track from agent
      livekitRoom.on(window.LivekitClient.RoomEvent.TrackSubscribed, (track, publication, participant) => {
        if (track.kind === window.LivekitClient.Track.Kind.Audio) {
          // Remove any existing agent audio element
          const oldAudio = document.getElementById("livekit-agent-audio");
          if (oldAudio && oldAudio.parentNode) {
            oldAudio.parentNode.removeChild(oldAudio);
          }
          const audioEl = track.attach();
          audioEl.id = "livekit-agent-audio";
          document.body.appendChild(audioEl);
          audioEl.play().catch((e) => console.log("LiveKit audio play warning:", e));
        }
      });

      // Handle data channel events from agent
      livekitRoom.on(window.LivekitClient.RoomEvent.DataReceived, (payload) => {
        try {
          const decoder = new TextDecoder();
          const data = JSON.parse(decoder.decode(payload));
          if (data.type === "state") {
            setAgentState(data.state);
          } else if (data.type === "transcript") {
            appendTranscriptBubble(data.role, data.text, data.language);
          } else if (data.type === "tool") {
            appendToolChip(data.name, data.ok, data.summary);
          } else if (data.type === "timing") {
            handleTimingEvent(data);
          } else if (data.type === "duck") {
            setAgentVolume(0.25);
          } else if (data.type === "unduck") {
            setAgentVolume(1.0);
          } else if (data.type === "barge_in") {
            if (bargeInDisplay) {
              bargeInDisplay.textContent = `${data.reason || "speech"} (${data.speech_ms ?? 0} ms)`;
            }
          } else if (data.type === "interrupt") {
            interruptAudio();
          } else if (data.type === "handoff") {
            appendHandoffNotice(data);
          }
        } catch (err) {
          console.warn("LiveKit data channel event error:", err);
        }
      });

      livekitRoom.on(window.LivekitClient.RoomEvent.Disconnected, () => {
        if (isCallActive) {
          showError("LiveKit call ended or disconnected.");
        }
        stopCall();
      });

      await livekitRoom.connect(tokenData.url, tokenData.token);

      // Unlock browser audio output under autoplay policies
      if (typeof livekitRoom.startAudio === "function") {
        await livekitRoom.startAudio().catch((e) => console.log("LiveKit startAudio warning:", e));
      }

      // Create and publish local mic track
      localLivekitTrack = await window.LivekitClient.createLocalAudioTrack({
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      });
      if (localLivekitTrack && localLivekitTrack.mediaStreamTrack && typeof localLivekitTrack.mediaStreamTrack.getSettings === "function") {
        console.log("LiveKit mic track settings applied:", localLivekitTrack.mediaStreamTrack.getSettings());
      }
      await livekitRoom.localParticipant.publishTrack(localLivekitTrack, {
        dtx: false,
      });

      // Connect mic to volume meter
      audioContext = new (window.AudioContext || window.webkitAudioContext)();
      if (audioContext.state === "suspended") {
        await audioContext.resume();
      }
      analyserNode = audioContext.createAnalyser();
      analyserNode.fftSize = 256;
      const mediaStream = new MediaStream([localLivekitTrack.mediaStreamTrack]);
      const sourceNode = audioContext.createMediaStreamSource(mediaStream);
      sourceNode.connect(analyserNode);
      startVolumeMeter();

      isCallActive = true;
      callBtn.disabled = false;
      callBtn.classList.add("in-call");
      callBtnText.textContent = "End Call";
      setAgentState("listening");

      if (chunksDisplay) chunksDisplay.textContent = "WebRTC (UDP)";
      if (rttDisplay) rttDisplay.textContent = "Active";
    } catch (err) {
      console.error("LiveKit startup failed:", err);
      showError(err.message || "Failed to start LiveKit call.");
      stopCall();
    }
  }

  // --- WebSocket Call Implementation (Fallback / Direct) ---
  async function startWebSocketCall() {
    // Initializes AudioContext, loads AudioWorklet, and connects to the /ws/call WebSocket.
    activeTransport = "websocket";
    clearError();
    callBtn.disabled = true;
    callBtnText.textContent = "Connecting (WS)...";

    try {
      audioContext = new (window.AudioContext || window.webkitAudioContext)();
      if (audioContext.state === "suspended") {
        await audioContext.resume();
      }

      await audioContext.audioWorklet.addModule("/worklet.js");

      try {
        micStream = await navigator.mediaDevices.getUserMedia({
          audio: {
            channelCount: 1,
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        });
      } catch (err) {
        throw new Error("Microphone permission denied. Please allow microphone access to talk with Samantha.");
      }

      const micSource = audioContext.createMediaStreamSource(micStream);
      analyserNode = audioContext.createAnalyser();
      analyserNode.fftSize = 256;
      micSource.connect(analyserNode);

      workletNode = new AudioWorkletNode(audioContext, "audio-recorder-processor");
      micSource.connect(workletNode);

      // WebSocket Connection
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      const wsUrl = activeWorkspace
        ? `${proto}//${window.location.host}/ws/call?workspace=${encodeURIComponent(activeWorkspace)}`
        : `${proto}//${window.location.host}/ws/call`;
      socket = new WebSocket(wsUrl);
      socket.binaryType = "arraybuffer";

      socket.onopen = () => {
        isCallActive = true;
        callBtn.disabled = false;
        callBtn.classList.add("in-call");
        callBtnText.textContent = "End Call";
        setAgentState("listening");
        startVolumeMeter();

        // Audio worklet frames to WebSocket
        workletNode.port.onmessage = (event) => {
          if (socket && socket.readyState === WebSocket.OPEN) {
            socket.send(event.data);
            chunksThisSecond++;
          }
        };

        // Periodic RTT Ping
        pingInterval = setInterval(() => {
          if (socket && socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ type: "ping", t: Date.now() }));
          }
        }, 2000);

        // Stats updates
        statsInterval = setInterval(() => {
          if (chunksDisplay) {
            chunksDisplay.textContent = `${chunksThisSecond} chunks/s`;
          }
          chunksThisSecond = 0;
        }, 1000);
      };

      socket.onmessage = (event) => {
        if (event.data instanceof ArrayBuffer) {
          playAudioChunk(new Int16Array(event.data));
        } else if (typeof event.data === "string") {
          try {
            const data = JSON.parse(event.data);
            if (data.type === "pong" && typeof data.t === "number") {
              const rtt = Date.now() - data.t;
              if (rttDisplay) rttDisplay.textContent = `${rtt} ms`;
            } else if (data.type === "state") {
              setAgentState(data.state);
            } else if (data.type === "transcript") {
              appendTranscriptBubble(data.role, data.text, data.language);
            } else if (data.type === "tool") {
              appendToolChip(data.name, data.ok, data.summary);
            } else if (data.type === "timing") {
              handleTimingEvent(data);
            } else if (data.type === "duck") {
              setAgentVolume(0.25);
            } else if (data.type === "unduck") {
              setAgentVolume(1.0);
            } else if (data.type === "barge_in") {
              if (bargeInDisplay) {
                bargeInDisplay.textContent = `${data.reason || "speech"} (${data.speech_ms ?? 0} ms)`;
              }
            } else if (data.type === "interrupt") {
              interruptAudio();
            } else if (data.type === "handoff") {
              appendHandoffNotice(data);
            }
          } catch (e) {
            console.error("JSON parse error:", e);
          }
        }
      };

      socket.onclose = () => {
        if (isCallActive) {
          showError("Call disconnected. You can retry starting the call below.");
        }
        stopCall();
      };

      socket.onerror = (err) => {
        console.error("WebSocket error:", err);
        showError("Server unreachable. Make sure the voice receptionist server is running.");
        stopCall();
      };
    } catch (err) {
      console.error("Call startup failed:", err);
      showError(err.message || "Failed to start call.");
      stopCall();
    }
  }

  // End Call Session
  function stopCall() {
    // Teardown audio streams, WebRTC / WebSocket connections, intervals, and reset call state.
    interruptAudio();
    isCallActive = false;

    // Disconnect LiveKit if active
    const agentAudio = document.getElementById("livekit-agent-audio");
    if (agentAudio && agentAudio.parentNode) {
      agentAudio.parentNode.removeChild(agentAudio);
    }
    if (localLivekitTrack) {
      localLivekitTrack.stop();
      localLivekitTrack = null;
    }
    if (livekitRoom) {
      livekitRoom.disconnect();
      livekitRoom = null;
    }

    // Disconnect WebSocket if active
    if (socket) {
      socket.onclose = null;
      socket.onerror = null;
      socket.close();
      socket = null;
    }

    if (pingInterval) {
      clearInterval(pingInterval);
      pingInterval = null;
    }
    if (statsInterval) {
      clearInterval(statsInterval);
      statsInterval = null;
    }
    if (animationFrameId) {
      cancelAnimationFrame(animationFrameId);
      animationFrameId = null;
    }

    if (micStream) {
      micStream.getTracks().forEach((t) => t.stop());
      micStream = null;
    }
    if (audioContext && audioContext.state !== "closed") {
      audioContext.close();
      audioContext = null;
    }

    analyserNode = null;
    workletNode = null;
    wsGainNode = null;
    chunksThisSecond = 0;
    meterFill.style.width = "0%";

    callBtn.disabled = false;
    callBtn.classList.remove("in-call");
    callBtnText.textContent = "Start Call";
    setAgentState("idle");

    if (rttDisplay) rttDisplay.textContent = "-- ms";
    if (chunksDisplay) chunksDisplay.textContent = "Ready";
  }

  // Master Call Trigger
  function startCall() {
    const selected = transportSelect ? transportSelect.value : "livekit";
    if (selected === "livekit" && window.LivekitClient) {
      startLiveKitCall();
    } else {
      startWebSocketCall();
    }
  }

  // Event Listeners
  callBtn.addEventListener("click", () => {
    if (isCallActive) {
      stopCall();
    } else {
      startCall();
    }
  });

  retryBtn.addEventListener("click", () => {
    clearError();
    startCall();
  });

  if (btnCopyTimings) {
    btnCopyTimings.addEventListener("click", copyTimingsAsCSV);
  }

  // Loopback test toggle
  if (loopbackCheckbox) {
    loopbackCheckbox.addEventListener("change", (e) => {
      if (socket && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "loopback", enabled: e.target.checked }));
      }
    });
  }

  // Keyboard accessibility: Space key toggles call
  window.addEventListener("keydown", (e) => {
    if (e.code === "Space" && e.target === document.body) {
      e.preventDefault();
      callBtn.click();
    }
  });

  // Update nav auth CTAs dynamically (guests see Sign In / Build Yours; signed-in users see My Dashboard)
  async function loadAuthNav() {
    try {
      const res = await fetch("/api/auth/me");
      if (!res.ok) return;
      const data = await res.json();
      const loginLink = document.getElementById("nav-signin");
      const buildLink = document.getElementById("nav-build");
      if (data.authenticated) {
        if (loginLink) loginLink.style.display = "none";
        if (buildLink) {
          buildLink.textContent = "My Dashboard";
          buildLink.href = "/dashboard";
        }
      }
    } catch (e) {}
  }

  // Init
  loadBusinessInfo();
  loadAuthNav();
})();
