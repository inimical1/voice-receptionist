// Client logic for the Admin Control Plane UI.
(function () {
  "use strict";

  let currentConfig = null;
  let currentSettings = null;
  let logTimer = null;

  const TAB_TITLES = {
    dashboard: "Dashboard",
    wizard: "Setup Wizard",
    agents: "Agents & Voice",
    catalog: "Bookings & Catalog",
    pipelines: "Tools & Pipelines",
    history: "Call History & Logs",
  };

  function el(tag, text, className) {
    // Creates a DOM element with escaped text content.
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function showToast(msg) {
    // Briefly displays a status toast message.
    const toast = document.getElementById("toast");
    toast.textContent = msg;
    toast.classList.remove("hidden");
    setTimeout(() => toast.classList.add("hidden"), 3200);
  }

  async function api(path, opts) {
    // Performs JSON fetch requests and throws readable server errors.
    const res = await fetch(path, opts);
    if (res.status === 401) {
      document.getElementById("login-overlay").classList.remove("hidden");
      throw new Error("Authentication required");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  function populateSelect(id, options, selected) {
    // Fills a <select> element from a list of string options.
    const select = document.getElementById(id);
    if (!select) return;
    select.innerHTML = "";
    options.forEach((opt) => {
      const o = document.createElement("option");
      o.value = opt;
      o.textContent = opt;
      if (opt === selected) o.selected = true;
      select.appendChild(o);
    });
  }

  function switchTab(tab) {
    // Switches visible sidebar workspace and refreshes its data.
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    document.getElementById("page-title").textContent = TAB_TITLES[tab] || tab;

    if (logTimer) {
      clearInterval(logTimer);
      logTimer = null;
    }
    if (tab === "history") {
      loadLogs();
      logTimer = setInterval(loadLogs, 3000);
    }
    refreshTab(tab).catch((err) => showToast(err.message));
  }

  async function refreshTab(tab) {
    // Loads backend data for the active tab.
    if (tab === "dashboard") return loadDashboard();
    if (tab === "wizard") return Promise.all([loadDashboard(), loadConfig(), loadSettings()]);
    if (tab === "agents") return Promise.all([loadDashboard(), loadSettings(), loadYaml(), loadAgents()]);
    if (tab === "catalog") return Promise.all([loadAppointments(), loadConfig()]);
    if (tab === "pipelines") return Promise.all([loadPipelines(), loadTools(), loadBackups(), loadAdminUsers()]);
    if (tab === "history") return Promise.all([loadCalls(), loadLogs(), loadVoicemails()]);
  }

  function statusDot(status) {
    // Maps topology/provider status names to dot class suffixes.
    if (status === "ready") return "dot--ok";
    if (status === "disabled") return "dot--disabled";
    return "dot--not-ready";
  }

  function renderTopology(status) {
    // Draws the PBX -> AI Engine -> Providers / Pipelines -> Local AI -> Models topology.
    const topo = status.topology;
    if (!topo) return;
    const sys = status.system || {};
    document.getElementById("sys-health").textContent = sys.healthy ? "All systems healthy" : "Degraded";
    document.getElementById("sys-calls").textContent = `${sys.active_calls ?? 0} calls`;
    document.getElementById("sys-providers").textContent = `${sys.providers_ready ?? 0}/${sys.providers_total ?? 0} providers ready`;
    document.getElementById("sys-local").textContent = `${sys.local_models_loaded ?? 0}/${sys.local_models_total ?? 3} local models loaded`;
    document.getElementById("topology-updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;

    const setNode = (id, statusValue, meta, foot) => {
      const node = document.getElementById(id);
      if (!node) return;
      node.classList.remove("is-ready", "is-not-ready", "is-disabled");
      node.classList.add(statusValue === "ready" ? "is-ready" : statusValue === "disabled" ? "is-disabled" : "is-not-ready");
      document.getElementById(id + "-meta").textContent = meta;
      const footEl = document.getElementById(id + "-foot");
      if (footEl) footEl.innerHTML = foot || "";
    };

    const pbx = topo.pbx;
    setNode(
      "node-pbx",
      pbx.status,
      pbx.ari_connected ? "● ARI Connected" : pbx.ok ? "● AudioSocket only" : "● Not connected",
      `Calls <strong>${pbx.calls ?? 0}</strong>`
    );
    const engine = topo.engine;
    setNode(
      "node-engine",
      engine.status,
      engine.ok ? "● Healthy" : "● Unhealthy",
      `Pipeline <em>${engine.pipeline || "—"}</em>`
    );

    const local = topo.local_ai;
    setNode(
      "node-local-ai",
      local.connected ? "ready" : local.ok ? "ready" : "not_ready",
      local.ok ? "● Connected" : "● Offline",
      `${local.loaded}/${local.total} models loaded`
    );

    document.getElementById("pl-stt").textContent = local.models?.stt?.name || "whisper";
    document.getElementById("pl-llm").textContent = local.models?.llm?.name || "ollama";
    document.getElementById("pl-tts").textContent = local.models?.tts?.name || "piper";
    document.getElementById("pc-stt").textContent = engine.stages?.stt || "—";
    document.getElementById("pc-llm").textContent = engine.stages?.llm || "—";
    document.getElementById("pc-tts").textContent = engine.stages?.tts || "—";

    const providerGrid = document.getElementById("provider-grid");
    providerGrid.innerHTML = "";
    (topo.providers || []).forEach((prov) => {
      const card = el("div", "", `provider-card is-${prov.status}${prov.default ? " is-default" : ""}`);
      const head = el("div", "", "provider-card__head");
      head.appendChild(el("i", "", `dot ${statusDot(prov.status)}`));
      head.appendChild(el("strong", prov.name));
      if (prov.default) head.appendChild(el("span", "default", "badge badge-default"));
      card.appendChild(head);
      card.appendChild(el("div", prov.model || prov.slug, "provider-card__model"));
      const foot = el("div", "", "provider-card__foot");
      foot.appendChild(el("span", prov.status === "ready" ? "Ready" : prov.status === "disabled" ? "DISABLED" : "NOT READY", "provider-card__status"));
      const toggle = el("button", prov.enabled ? "Disable" : "Enable", "btn btn-ghost btn-xs");
      toggle.type = "button";
      toggle.onclick = async () => {
        try {
          await api(`/api/admin/providers/${encodeURIComponent(prov.id)}/toggle`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ enabled: !prov.enabled }),
          });
          showToast(`${prov.name} ${prov.enabled ? "disabled" : "enabled"}`);
          await loadDashboard();
        } catch (err) {
          showToast(err.message);
        }
      };
      foot.appendChild(toggle);
      card.appendChild(foot);
      providerGrid.appendChild(card);
    });

    const modelGrid = document.getElementById("model-grid");
    modelGrid.innerHTML = "";
    (topo.models || []).forEach((model) => {
      const card = el("div", "", `model-card ${model.ok ? "is-ready" : "is-not-ready"}`);
      card.appendChild(el("span", model.label, "model-card__label"));
      card.appendChild(el("strong", model.name, "model-card__name"));
      const meta = el("div", "", "model-card__meta");
      meta.appendChild(el("span", `via ${model.source || "local"}`, "muted"));
      meta.appendChild(el("span", model.ok ? "●" : "○", `model-card__dot ${model.ok ? "is-ok" : "is-bad"}`));
      card.appendChild(meta);
      modelGrid.appendChild(card);
    });

    const legend = document.getElementById("topo-legend");
    legend.innerHTML = "";
    (topo.legend || []).forEach((item) => {
      const span = el("span", "", "legend-item");
      const dotClass =
        item.id === "ready" ? "dot--ok" : item.id === "disabled" ? "dot--disabled" : item.id === "not_ready" ? "dot--not-ready" : "dot--default";
      span.appendChild(el("i", "", `dot ${dotClass}`));
      span.appendChild(document.createTextNode(item.label));
      legend.appendChild(span);
    });
  }

  async function loadDashboard() {
    // Fetches component health and dashboard counters.
    const status = await api("/api/admin/status");
    document.getElementById("stat-active-calls").textContent = status.counts.active_calls;
    document.getElementById("stat-booked").textContent = status.counts.booked_appointments;
    document.getElementById("stat-total-calls").textContent = status.counts.total_calls;
    document.getElementById("stat-latency").textContent = status.avg_response_ms ? `${status.avg_response_ms} ms` : "--";

    renderTopology(status);

    const list = document.getElementById("health-list");
    list.innerHTML = "";
    const checks = [
      ["PostgreSQL", status.postgres.ok, status.postgres.ok ? "Connected" : status.postgres.error || "Down"],
      ["call_history table", status.postgres.call_history_table, status.postgres.call_history_table ? "Ready" : "Apply db/supabase_schema.sql"],
      ["LiveKit WebRTC", status.livekit.ok, status.livekit.ok ? "Reachable" : "Offline"],
      ["Asterisk ARI", Boolean(status.ari && status.ari.ok), status.ari && status.ari.ok ? `Connected · ${status.ari.active_calls} calls` : "Not configured"],
      ["Asterisk AudioSocket", Boolean(status.audiosocket && status.audiosocket.ok), status.audiosocket && status.audiosocket.ok ? `Listening :${status.audiosocket_port}` : "Offline (AUDIOSOCKET_ENABLED=1)"],
      ["Local AI server", Boolean(status.local_ai && status.local_ai.ok), `${status.local_ai?.loaded ?? 0}/${status.local_ai?.total ?? 3} models loaded`],
      ["Gemini Live Key", status.gemini_key_configured, status.gemini_key_configured ? "SET (Free)" : "Missing"],
      ["Deepgram Key", status.deepgram_key_configured, status.deepgram_key_configured ? "SET ($200)" : "Missing"],
      ["Sarvam API Key", status.sarvam_key_configured, status.sarvam_key_configured ? "SET" : "Missing"],
    ];
    checks.forEach(([label, ok, text]) => {
      const item = el("div", "", "health-item");
      item.appendChild(el("span", label));
      item.appendChild(el("span", text, `badge ${ok ? "badge-ok" : "badge-warn"}`));
      list.appendChild(item);
    });

    populateSelect("wiz-model", status.available_models, currentSettings?.llm_model || "sarvam-105b-conversations");
    populateSelect("wiz-speaker", status.available_speakers, currentSettings?.tts_speaker || "priya");
    populateSelect("set-model", status.available_models, currentSettings?.llm_model || "sarvam-105b-conversations");
    populateSelect("set-speaker", status.available_speakers, currentSettings?.tts_speaker || "priya");

    const ctxSelect = document.getElementById("dash-context");
    if (ctxSelect && Array.isArray(status.available_contexts)) {
      ctxSelect.innerHTML = "";
      status.available_contexts.forEach((c) => {
        const opt = document.createElement("option");
        opt.value = c.id;
        opt.textContent = `${c.name} (${c.type})`;
        if (c.id === status.active_context) opt.selected = true;
        ctxSelect.appendChild(opt);
      });
    }
  }

  async function loadConfig() {
    // Loads validated salon config and updates wizard + services views.
    currentConfig = await api("/api/admin/config");
    document.getElementById("wiz-name").value = currentConfig.business.name || "";
    document.getElementById("wiz-tz").value = currentConfig.business.timezone || "Asia/Kolkata";
    renderServices();
  }

  async function loadSettings() {
    // Loads runtime settings into wizard and agent forms.
    currentSettings = await api("/api/admin/settings");
    document.getElementById("wiz-pipeline").value = currentSettings.active_pipeline;
    document.getElementById("wiz-port").value = currentSettings.audiosocket_port;
    document.getElementById("set-pipeline").value = currentSettings.active_pipeline;
    document.getElementById("set-vad-mode").value = currentSettings.vad_mode;
    document.getElementById("set-hangover").value = currentSettings.vad_hangover_ms;
    document.getElementById("set-energy-thr").value = currentSettings.vad_energy_threshold;
    document.getElementById("set-barge-thr").value = currentSettings.barge_in_threshold;
    document.getElementById("set-barge-ms").value = currentSettings.barge_in_ms;
    document.getElementById("set-bc-ms").value = currentSettings.backchannel_max_ms;
    document.getElementById("set-transfer").value = currentSettings.transfer_extension || "200";
    document.getElementById("set-duck").checked = Boolean(currentSettings.duck_enabled);
    const stageFields = {
      "stage-stt": currentSettings.stage_stt,
      "stage-llm": currentSettings.stage_llm,
      "stage-tts": currentSettings.stage_tts,
      "local-stt-url": currentSettings.local_stt_url,
      "local-stt-model": currentSettings.local_stt_model,
      "local-llm-url": currentSettings.local_llm_url,
      "local-llm-model": currentSettings.local_llm_model,
      "local-tts-url": currentSettings.local_tts_url,
      "local-tts-model": currentSettings.local_tts_model,
    };
    Object.entries(stageFields).forEach(([id, value]) => {
      const node = document.getElementById(id);
      if (node && value !== undefined && value !== null) node.value = value;
    });
  }

  async function loadYaml() {
    // Loads raw salon.yaml into the code editor.
    const data = await api("/api/admin/config/yaml");
    document.getElementById("yaml-editor").value = data.yaml_text;
  }

  function renderServices() {
    // Renders editable service catalog rows with delete actions.
    const box = document.getElementById("services-list");
    box.innerHTML = "";
    (currentConfig?.services || []).forEach((s, idx) => {
      const row = el("div", "", "list-item");
      row.appendChild(el("div", `${s.name} — ${s.duration_minutes} mins · ₹${s.price_inr}`));
      const del = el("button", "Remove", "btn btn-danger");
      del.type = "button";
      del.onclick = async () => {
        currentConfig.services.splice(idx, 1);
        await api("/api/admin/config", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(currentConfig),
        });
        renderServices();
        showToast("Service removed (backup created).");
      };
      row.appendChild(del);
      box.appendChild(row);
    });
  }

  async function loadAppointments() {
    // Populates live Postgres appointments table with cancel controls.
    const { appointments } = await api("/api/admin/appointments");
    const tbody = document.getElementById("appointments-body");
    tbody.innerHTML = "";
    if (!appointments.length) {
      const tr = el("tr");
      const td = el("td", "No appointments found yet.");
      td.colSpan = 8;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    appointments.forEach((a) => {
      const tr = el("tr");
      tr.appendChild(el("td", `#${a.id}`));
      tr.appendChild(el("td", a.business_id || "—"));
      tr.appendChild(el("td", a.service));
      tr.appendChild(el("td", (a.start_ts || "").slice(0, 16).replace("T", " ")));
      tr.appendChild(el("td", a.customer_name));
      tr.appendChild(el("td", a.customer_phone));
      tr.appendChild(el("td")).appendChild(el("span", a.status, `badge ${a.status === "booked" ? "badge-ok" : "badge-err"}`));
      const actionCell = tr.appendChild(el("td"));
      if (a.status === "booked") {
        const btn = el("button", "Cancel", "btn btn-danger");
        btn.onclick = async () => {
          await api(`/api/admin/appointments/${a.id}/cancel`, { method: "POST" });
          showToast(`Cancelled appointment #${a.id}`);
          loadAppointments();
        };
        actionCell.appendChild(btn);
      } else {
        actionCell.textContent = "--";
      }
      tbody.appendChild(tr);
    });
  }

  async function loadPipelines() {
    // Displays available voice pipeline definitions.
    const { pipelines } = await api("/api/admin/pipelines");
    const box = document.getElementById("pipelines-list");
    box.innerHTML = "";
    pipelines.forEach((p) => {
      const item = el("div", "", "list-item");
      const left = el("div");
      left.appendChild(el("strong", p.name));
      left.appendChild(el("div", `STT: ${p.stt} | LLM: ${p.llm} | TTS: ${p.tts}`, "muted"));
      item.appendChild(left);
      item.appendChild(el("span", p.cost, "badge badge-ok"));
      box.appendChild(item);
    });
  }

  async function loadTools() {
    // Renders registered LLM tool definitions.
    const { tools } = await api("/api/admin/tools");
    const box = document.getElementById("tools-list");
    box.innerHTML = "";
    tools.forEach((t) => {
      const fn = t.function || t;
      const item = el("div", "", "list-item");
      const left = el("div");
      left.appendChild(el("strong", fn.name));
      left.appendChild(el("div", fn.description || "", "muted"));
      item.appendChild(left);
      item.appendChild(el("span", "active", "badge badge-ok"));
      box.appendChild(item);
    });
  }

  async function loadBackups() {
    // Lists timestamped YAML backups with one-click rollback.
    const { backups } = await api("/api/admin/backups");
    const tbody = document.getElementById("backups-body");
    tbody.innerHTML = "";
    if (!backups.length) {
      const tr = el("tr");
      const td = el("td", "No backups yet — one is created automatically whenever you save config.");
      td.colSpan = 5;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    backups.forEach((b) => {
      const tr = el("tr");
      tr.appendChild(el("td", b.name));
      tr.appendChild(el("td", b.target));
      tr.appendChild(el("td", b.created_at));
      tr.appendChild(el("td", `${b.size_bytes} B`));
      const btn = el("button", "Restore", "btn btn-ghost btn-sm");
      btn.onclick = async () => {
        const res = await api(`/api/admin/backups/${encodeURIComponent(b.name)}/restore`, { method: "POST" });
        showToast(`Restored ${res.restored_file}`);
        loadBackups();
      };
      tr.appendChild(el("td")).appendChild(btn);
      tbody.appendChild(tr);
    });
  }

  function callFilterQuery() {
    // Builds the query string for call history filters from the toolbar inputs.
    const params = new URLSearchParams();
    const search = document.getElementById("calls-search")?.value.trim();
    const status = document.getElementById("calls-status")?.value;
    const transport = document.getElementById("calls-transport")?.value;
    if (search) params.set("search", search);
    if (status) params.set("status", status);
    if (transport) params.set("transport", transport);
    return params.toString();
  }

  async function loadCalls() {
    // Lists active and historical call records using the active history filters.
    const qs = callFilterQuery();
    const { calls } = await api(`/api/admin/calls${qs ? `?${qs}` : ""}`);
    const tbody = document.getElementById("calls-body");
    tbody.innerHTML = "";
    if (!calls.length) {
      const tr = el("tr");
      const td = el("td", "No calls recorded yet. Place a call from / to populate history.");
      td.colSpan = 8;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    calls.forEach((c) => {
      const tr = el("tr");
      tr.appendChild(el("td", c.call_id));
      tr.appendChild(el("td", c.transport));
      tr.appendChild(el("td", `${c.duration_s ?? 0}s`));
      tr.appendChild(el("td", c.turn_count ?? 0));
      tr.appendChild(el("td", c.barge_in_count ?? 0));
      tr.appendChild(el("td", c.avg_response_ms ?? "--"));
      tr.appendChild(el("td")).appendChild(el("span", c.status, `badge ${c.status === "active" ? "badge-ok" : "badge-warn"}`));
      const btn = el("button", "View", "btn btn-ghost btn-sm");
      btn.onclick = () => showCallDetail(c);
      tr.appendChild(el("td")).appendChild(btn);
      tbody.appendChild(tr);
    });
  }

  function showCallDetail(call) {
    // Displays audio replay, per-turn latency waterfall, interleaved event markers, transcript, and handoff payload.
    const box = document.getElementById("call-detail");
    box.innerHTML = "";
    box.classList.remove("hidden");
    box.appendChild(el("strong", `Call Trace & Replay — ${call.call_id} (${call.transport})`));

    if (call.recording_path) {
      const audioWrap = el("div", "", "transcript-line");
      const audio = document.createElement("audio");
      audio.controls = true;
      audio.preload = "none";
      audio.src = `/api/admin/calls/${encodeURIComponent(call.call_id)}/audio`;
      audioWrap.appendChild(audio);
      box.appendChild(audioWrap);
    }

    const traces = call.turn_traces || [];
    if (traces.length) {
      box.appendChild(el("div", "Per-Turn Latency Waterfall (ms):", "muted"));
      traces.forEach((tr) => {
        const line = `Turn ${tr.turn}: VAD ${tr.hangover_ms}ms → STT ${tr.stt_ms}ms → LLM TTFT ${tr.llm_first_token_ms}ms → Tool ${tr.tool_ms || 0}ms → TTS ${tr.tts_first_chunk_ms}ms | Total ${tr.response_ms}ms`;
        box.appendChild(el("div", line, "transcript-line"));
      });
    }

    const timeline = [];
    (call.transcript || []).forEach((t) => {
      timeline.push({ ts: t.ts || "", text: `[${t.role}] ${t.text}` });
    });
    (call.events || []).forEach((ev) => {
      const lat = ev.latency_ms != null ? ` (${ev.latency_ms}ms)` : "";
      timeline.push({ ts: ev.ts || "", text: `${ev.marker}${lat} ${ev.detail || ""}`.trim() });
    });
    timeline.sort((a, b) => String(a.ts).localeCompare(String(b.ts)));

    if (!timeline.length) {
      box.appendChild(el("p", "No transcript or event markers captured for this call.", "muted"));
    } else {
      timeline.forEach((item) => {
        box.appendChild(el("div", item.text, "transcript-line"));
      });
    }

    if (call.handoff_payload) {
      box.appendChild(el("div", "Structured Handoff Payload:", "muted"));
      const pre = el("pre", JSON.stringify(call.handoff_payload, null, 2), "code-box");
      box.appendChild(pre);
    }
  }

  async function loadLogs() {
    // Fetches filtered live engine logs from the server ring buffer.
    const level = document.getElementById("log-level").value;
    const qs = level ? `?level=${encodeURIComponent(level)}` : "";
    const { logs } = await api(`/api/admin/logs${qs}`);
    const box = document.getElementById("logs-box");
    box.textContent = logs.length
      ? logs.map((l) => `${l.ts} [${l.level}] ${l.logger}: ${l.message}`).join("\n")
      : "No logs yet.";
    box.scrollTop = box.scrollHeight;
  }

  async function loadVoicemails() {
    // Renders saved voicemail messages left by callers.
    const { voicemails } = await api("/api/admin/voicemails");
    const tbody = document.getElementById("voicemails-body");
    if (!tbody) return;
    tbody.innerHTML = "";
    if (!voicemails.length) {
      const tr = el("tr");
      const td = el("td", "No voicemails yet.");
      td.colSpan = 6;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    voicemails.forEach((v) => {
      const tr = el("tr");
      tr.appendChild(el("td", `#${v.id}`));
      tr.appendChild(el("td", v.business_id || "—"));
      tr.appendChild(el("td", v.caller_name));
      tr.appendChild(el("td", v.caller_phone));
      tr.appendChild(el("td", v.message));
      tr.appendChild(el("td", (v.created_at || "").slice(0, 16).replace("T", " ")));
      tbody.appendChild(tr);
    });
  }

  async function loadAgents() {
    // Renders named voice agent presets with activation controls.
    const data = await api("/api/admin/agents");
    const box = document.getElementById("agents-list");
    if (!box) return;
    box.innerHTML = "";
    (data.agents || []).forEach((a) => {
      const item = el("div", "", "list-item");
      const left = el("div");
      left.appendChild(el("strong", a.name));
      left.appendChild(el("div", [a.description, a.tone, a.voice].filter(Boolean).join(" · ") || "Default persona", "muted"));
      item.appendChild(left);
      const isActive = (data.active_agent || "").toLowerCase() === a.name.toLowerCase();
      const btn = el("button", isActive ? "Active" : "Activate", `btn ${isActive ? "btn-ghost" : "btn-primary"} btn-sm`);
      btn.type = "button";
      btn.disabled = isActive;
      btn.onclick = async () => {
        await api(`/api/admin/agents/${encodeURIComponent(a.id)}/activate`, { method: "POST" });
        showToast(`Activated ${a.name}`);
        loadAgents();
        loadDashboard();
      };
      item.appendChild(btn);
      box.appendChild(item);
    });
  }

  async function loadAdminUsers() {
    // Renders named administrators with role change / remove controls.
    const { users } = await api("/api/admin/users");
    const box = document.getElementById("admin-users-list");
    if (!box) return;
    box.innerHTML = "";
    if (!users.length) {
      box.appendChild(el("div", "No named administrators yet — the legacy ADMIN_PASSWORD login is still active.", "muted"));
      return;
    }
    users.forEach((u) => {
      const item = el("div", "", "list-item");
      const left = el("div");
      left.appendChild(el("strong", `${u.username} (${u.role})`));
      left.appendChild(el("div", u.full_name || "—", "muted"));
      item.appendChild(left);
      const del = el("button", "Remove", "btn btn-danger btn-sm");
      del.type = "button";
      del.onclick = async () => {
        try {
          await api(`/api/admin/users/${encodeURIComponent(u.id)}`, { method: "DELETE" });
          showToast(`Removed ${u.username}`);
          loadAdminUsers();
        } catch (err) {
          showToast(err.message);
        }
      };
      item.appendChild(del);
      box.appendChild(item);
    });
  }

  async function init() {
    // Checks auth status, binds handlers, and renders the Dashboard.
    const auth = await fetch("/api/admin/auth/status").then((r) => r.json());
    const banner = document.getElementById("mode-banner");
    if (auth.local_dev_mode) {
      banner.textContent = "Local Dev Mode — set ADMIN_PASSWORD in .env to require sign-in.";
    } else {
      banner.textContent = "Authenticated session — Les Control Plane";
      document.getElementById("btn-logout").classList.remove("hidden");
    }
    if (auth.auth_required && !auth.authenticated) {
      document.getElementById("login-overlay").classList.remove("hidden");
      return;
    }
    await loadSettings();
    await loadDashboard();
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("btn-refresh").addEventListener("click", () => {
    const active = document.querySelector(".nav-item.active")?.dataset.tab || "dashboard";
    refreshTab(active).then(() => showToast("Refreshed")).catch((err) => showToast(err.message));
  });

  document.getElementById("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pwd = document.getElementById("login-password").value;
    const username = (document.getElementById("login-username")?.value || "").trim();
    try {
      await api("/api/admin/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: pwd, username: username || null }),
      });
      document.getElementById("login-overlay").classList.add("hidden");
      document.getElementById("login-error").textContent = "";
      init();
    } catch (err) {
      document.getElementById("login-error").textContent = err.message;
    }
  });

  document.getElementById("btn-logout").addEventListener("click", async () => {
    await api("/api/admin/auth/logout", { method: "POST" });
    location.reload();
  });

  document.getElementById("wizard-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!currentConfig) await loadConfig();
    currentConfig.business.name = document.getElementById("wiz-name").value.trim();
    currentConfig.business.timezone = document.getElementById("wiz-tz").value.trim();
    await api("/api/admin/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(currentConfig),
    });
    await api("/api/admin/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        setup_completed: true,
        active_pipeline: document.getElementById("wiz-pipeline").value,
        llm_model: document.getElementById("wiz-model").value,
        tts_speaker: document.getElementById("wiz-speaker").value,
        audiosocket_port: Number(document.getElementById("wiz-port").value),
      }),
    });
    showToast("Setup saved (backups created).");
  });

  document.getElementById("agent-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/admin/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        active_pipeline: document.getElementById("set-pipeline").value,
        llm_model: document.getElementById("set-model").value,
        tts_speaker: document.getElementById("set-speaker").value,
        vad_mode: document.getElementById("set-vad-mode").value,
        vad_hangover_ms: Number(document.getElementById("set-hangover").value),
        vad_energy_threshold: Number(document.getElementById("set-energy-thr").value),
        barge_in_threshold: Number(document.getElementById("set-barge-thr").value),
        barge_in_ms: Number(document.getElementById("set-barge-ms").value),
        backchannel_max_ms: Number(document.getElementById("set-bc-ms").value),
        transfer_extension: document.getElementById("set-transfer").value.trim(),
        duck_enabled: document.getElementById("set-duck").checked,
      }),
    });
    showToast("Engine settings saved (backup created).");
  });

  document.getElementById("btn-save-yaml").addEventListener("click", async () => {
    const yaml_text = document.getElementById("yaml-editor").value;
    try {
      await api("/api/admin/config/yaml", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ yaml_text }),
      });
      showToast("YAML validated and saved (backup created).");
    } catch (err) {
      showToast(`Validation error: ${err.message}`);
    }
  });

  document.getElementById("btn-add-service").addEventListener("click", async () => {
    const name = document.getElementById("svc-name").value.trim();
    const duration_minutes = Number(document.getElementById("svc-dur").value);
    const price_inr = Number(document.getElementById("svc-price").value);
    if (!name || duration_minutes <= 0) return showToast("Enter a valid service name and duration.");
    if (!currentConfig) await loadConfig();
    currentConfig.services.push({ name, duration_minutes, price_inr });
    await api("/api/admin/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(currentConfig),
    });
    document.getElementById("svc-name").value = "";
    renderServices();
    showToast("Service added (backup created).");
  });

  document.getElementById("btn-switch-context").addEventListener("click", async () => {
    const active_context = document.getElementById("dash-context").value;
    await api("/api/admin/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active_context }),
    });
    currentConfig = null;
    await loadDashboard();
    showToast(`Switched active business to '${active_context}'!`);
  });

  document.getElementById("stage-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/admin/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        stage_stt: document.getElementById("stage-stt").value,
        stage_llm: document.getElementById("stage-llm").value,
        stage_tts: document.getElementById("stage-tts").value,
        local_stt_url: document.getElementById("local-stt-url").value.trim(),
        local_stt_model: document.getElementById("local-stt-model").value.trim(),
        local_llm_url: document.getElementById("local-llm-url").value.trim(),
        local_llm_model: document.getElementById("local-llm-model").value.trim(),
        local_tts_url: document.getElementById("local-tts-url").value.trim(),
        local_tts_model: document.getElementById("local-tts-model").value.trim(),
      }),
    });
    showToast("Pipeline composer settings saved (backup created).");
    loadDashboard();
  });

  document.getElementById("btn-filter-calls").addEventListener("click", () => loadCalls().catch((err) => showToast(err.message)));

  document.getElementById("btn-export-calls-csv").addEventListener("click", () => {
    const qs = callFilterQuery();
    window.open(`/api/admin/calls/export?format=csv${qs ? `&${qs}` : ""}`, "_blank");
  });

  document.getElementById("btn-export-calls-json").addEventListener("click", () => {
    const qs = callFilterQuery();
    window.open(`/api/admin/calls/export?format=json${qs ? `&${qs}` : ""}`, "_blank");
  });

  document.getElementById("new-agent-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = document.getElementById("new-agent-name").value.trim();
    if (!name) return;
    try {
      await api("/api/admin/agents", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          tone: document.getElementById("new-agent-tone").value.trim(),
          voice: document.getElementById("new-agent-voice").value.trim(),
        }),
      });
      document.getElementById("new-agent-form").reset();
      showToast("Agent added");
      loadAgents();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("new-admin-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const username = document.getElementById("new-admin-username").value.trim();
    const password = document.getElementById("new-admin-password").value;
    const role = document.getElementById("new-admin-role").value;
    try {
      await api("/api/admin/users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password, role }),
      });
      document.getElementById("new-admin-form").reset();
      showToast(`Administrator '${username}' created`);
      loadAdminUsers();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("log-level").addEventListener("change", loadLogs);

  init().catch((err) => showToast(err.message));
})();
