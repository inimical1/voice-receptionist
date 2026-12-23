(function () {
  "use strict";

  let workspaces = [];
  let activeWorkspaceId = null;
  let creatingNew = false;

  const pageTitle = document.getElementById("page-title");
  const toastEl = document.getElementById("toast");
  const workspaceSelect = document.getElementById("workspace-select");
  const workspaceSubtitle = document.getElementById("workspace-subtitle");
  const userBadge = document.getElementById("user-badge");
  const builderError = document.getElementById("builder-error");
  const builderHeading = document.getElementById("builder-heading");
  const btnDeleteWs = document.getElementById("btn-delete-workspace");
  const servicesBox = document.getElementById("builder-services");
  const faqsBox = document.getElementById("builder-faqs");
  const shareLink = document.getElementById("share-link");
  const btnOpenShare = document.getElementById("btn-open-share");
  const linkLiveCall = document.getElementById("link-live-call");

  function showToast(msg) {
    toastEl.textContent = msg;
    toastEl.classList.remove("hidden");
    setTimeout(() => toastEl.classList.add("hidden"), 2800);
  }

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }

  async function api(url, opts) {
    const res = await fetch(url, opts);
    if (res.status === 401) {
      window.location.href = "/auth";
      throw new Error("Unauthorized");
    }
    const data = await res.json();
    if (!res.ok) {
      const detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || "Request failed");
      throw new Error(detail);
    }
    return data;
  }

  function switchTab(tabId) {
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabId}`));
    const titles = {
      overview: "Overview",
      builder: creatingNew ? "New Receptionist" : "Build / Edit Receptionist",
      bookings: "My Bookings",
      calls: "Call History",
    };
    pageTitle.textContent = titles[tabId] || "Dashboard";
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  function addServiceRow(svc) {
    const row = document.createElement("div");
    row.className = "inline-form";
    row.style.marginTop = "0";
    const nameIn = document.createElement("input");
    nameIn.type = "text";
    nameIn.placeholder = "Service name";
    nameIn.value = svc ? svc.name : "";
    nameIn.style.flex = "2";
    nameIn.required = true;
    nameIn.dataset.field = "name";

    const durIn = document.createElement("input");
    durIn.type = "number";
    durIn.min = "5";
    durIn.placeholder = "Mins";
    durIn.value = svc ? svc.duration_minutes : 30;
    durIn.style.width = "90px";
    durIn.required = true;
    durIn.dataset.field = "duration";

    const priceIn = document.createElement("input");
    priceIn.type = "number";
    priceIn.min = "0";
    priceIn.placeholder = "Price INR";
    priceIn.value = svc ? svc.price_inr : 500;
    priceIn.style.width = "110px";
    priceIn.required = true;
    priceIn.dataset.field = "price";

    const delBtn = el("button", "Remove", "btn btn-danger");
    delBtn.type = "button";
    delBtn.addEventListener("click", () => row.remove());

    row.append(nameIn, durIn, priceIn, delBtn);
    servicesBox.appendChild(row);
  }

  function addFaqRow(faq) {
    const row = document.createElement("div");
    row.className = "inline-form";
    row.style.marginTop = "0";
    const qIn = document.createElement("input");
    qIn.type = "text";
    qIn.placeholder = "Question";
    qIn.value = faq ? faq.question : "";
    qIn.style.flex = "1";
    qIn.dataset.field = "q";

    const aIn = document.createElement("input");
    aIn.type = "text";
    aIn.placeholder = "Answer";
    aIn.value = faq ? faq.answer : "";
    aIn.style.flex = "1.4";
    aIn.dataset.field = "a";

    const delBtn = el("button", "Remove", "btn btn-danger");
    delBtn.type = "button";
    delBtn.addEventListener("click", () => row.remove());

    row.append(qIn, aIn, delBtn);
    faqsBox.appendChild(row);
  }

  function populateBuilder(ws) {
    builderError.textContent = "";
    servicesBox.innerHTML = "";
    faqsBox.innerHTML = "";
    if (!ws) {
      creatingNew = true;
      builderHeading.textContent = "Create New Business Receptionist";
      btnDeleteWs.classList.add("hidden");
      document.getElementById("b-name").value = "";
      document.getElementById("b-type").value = "clinic";
      document.getElementById("b-tz").value = "Asia/Kolkata";
      document.getElementById("b-langs").value = "en, hi";
      document.getElementById("b-hours-wk").value = "09:00-20:00";
      document.getElementById("b-hours-sun").value = "10:00-18:00";
      document.getElementById("b-pipeline").value = "gemini_live";
      document.getElementById("b-voice").value = "Aoede";
      document.getElementById("b-tone").value = "Warm, concise, helpful front-desk receptionist. Speak in 1 to 2 short sentences.";
      document.getElementById("b-handoff").value = "I will have a team member call you right back. May I note your name and phone number?";
      addServiceRow({ name: "General Consultation", duration_minutes: 30, price_inr: 500 });
      return;
    }

    creatingNew = false;
    builderHeading.textContent = `Edit: ${ws.business_name}`;
    btnDeleteWs.classList.remove("hidden");
    const cfg = ws.config || {};
    const biz = cfg.business || {};
    const hours = biz.hours || {};
    const voice = ws.voice_settings || {};
    document.getElementById("b-name").value = biz.name || ws.business_name;
    document.getElementById("b-type").value = biz.type || ws.business_type;
    document.getElementById("b-tz").value = biz.timezone || "Asia/Kolkata";
    document.getElementById("b-langs").value = (biz.languages || ["en"]).join(", ");
    document.getElementById("b-hours-wk").value = hours["mon-sat"] || Object.values(hours)[0] || "09:00-20:00";
    document.getElementById("b-hours-sun").value = hours["sun"] || "";
    document.getElementById("b-pipeline").value = voice.pipeline || "gemini_live";
    document.getElementById("b-voice").value = voice.voice || "Aoede";
    document.getElementById("b-tone").value = cfg.tone || "";
    document.getElementById("b-handoff").value = cfg.handoff_message || "";
    (cfg.services || []).forEach(addServiceRow);
    (cfg.faqs || []).forEach(addFaqRow);
  }

  function updateShareLinks(ws) {
    const url = ws ? `${window.location.origin}/?workspace=${encodeURIComponent(ws.id)}#demo` : `${window.location.origin}/#demo`;
    shareLink.value = url;
    btnOpenShare.href = url;
    linkLiveCall.href = url;
  }

  async function refreshWorkspaceData() {
    const ws = workspaces.find((w) => w.id === activeWorkspaceId) || null;
    const emptyState = document.getElementById("empty-state");
    const overviewContent = document.getElementById("overview-content");
    if (!ws) {
      emptyState.classList.remove("hidden");
      overviewContent.classList.add("hidden");
      workspaceSubtitle.textContent = "Create your first business-specific voice receptionist to get started.";
      updateShareLinks(null);
      populateBuilder(null);
      return;
    }

    emptyState.classList.add("hidden");
    overviewContent.classList.remove("hidden");
    workspaceSubtitle.textContent = `${ws.business_name} (${ws.business_type}) · ID: ${ws.id}`;
    updateShareLinks(ws);
    populateBuilder(ws);
    document.getElementById("stat-services").textContent = String((ws.config.services || []).length);

    await Promise.all([loadBookings(ws.id), loadCalls(ws.id)]);
  }

  async function loadBookings(wsId) {
    const { appointments } = await api(`/api/workspaces/${encodeURIComponent(wsId)}/appointments`);
    const booked = appointments.filter((a) => a.status === "booked").length;
    document.getElementById("stat-booked").textContent = String(booked);

    const tbody = document.getElementById("bookings-body");
    tbody.innerHTML = "";
    if (!appointments.length) {
      const tr = el("tr");
      const td = el("td", "No bookings yet. Share your live link or run a test call!");
      td.colSpan = 7;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    appointments.forEach((a) => {
      const tr = el("tr");
      tr.appendChild(el("td", String(a.id)));
      tr.appendChild(el("td", a.service));
      tr.appendChild(el("td", String(a.start_ts).replace("T", " ").slice(0, 16)));
      tr.appendChild(el("td", a.customer_name));
      tr.appendChild(el("td", a.customer_phone));
      const badge = el("span", a.status, a.status === "booked" ? "badge badge-ok" : "badge badge-warn");
      const tdStatus = el("td");
      tdStatus.appendChild(badge);
      tr.appendChild(tdStatus);
      const tdAct = el("td");
      if (a.status === "booked") {
        const cancelBtn = el("button", "Cancel", "btn btn-danger");
        cancelBtn.type = "button";
        cancelBtn.addEventListener("click", async () => {
          await api(`/api/workspaces/${encodeURIComponent(wsId)}/appointments/${a.id}/cancel`, { method: "POST" });
          showToast(`Cancelled booking #${a.id}`);
          await loadBookings(wsId);
        });
        tdAct.appendChild(cancelBtn);
      } else {
        tdAct.textContent = "—";
      }
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    });
  }

  async function loadCalls(wsId) {
    const { calls } = await api(`/api/workspaces/${encodeURIComponent(wsId)}/calls`);
    document.getElementById("stat-calls").textContent = String(calls.length);
    const lats = calls.map((c) => c.avg_response_ms).filter((v) => typeof v === "number");
    document.getElementById("stat-latency").textContent = lats.length
      ? `${Math.round(lats.reduce((a, b) => a + b, 0) / lats.length)} ms`
      : "--";

    const tbody = document.getElementById("calls-body");
    tbody.innerHTML = "";
    if (!calls.length) {
      const tr = el("tr");
      const td = el("td", "No calls logged yet.");
      td.colSpan = 6;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    calls.forEach((c) => {
      const tr = el("tr");
      tr.appendChild(el("td", c.call_id));
      tr.appendChild(el("td", c.transport));
      tr.appendChild(el("td", `${Number(c.duration_s || 0).toFixed(1)}s`));
      tr.appendChild(el("td", String(c.turn_count || 0)));
      tr.appendChild(el("td", c.avg_response_ms ? `${Math.round(c.avg_response_ms)} ms` : "--"));
      const tdStatus = el("td");
      tdStatus.appendChild(el("span", c.status || "completed", "badge badge-ok"));
      tr.appendChild(tdStatus);
      tbody.appendChild(tr);
    });
  }

  async function loadAll() {
    const me = await api("/api/auth/me");
    if (!me.authenticated) {
      window.location.href = "/auth";
      return;
    }
    userBadge.textContent = me.user.full_name || me.user.email;

    const data = await api("/api/workspaces");
    workspaces = data.workspaces || [];
    workspaceSelect.innerHTML = "";
    workspaces.forEach((w) => {
      const opt = el("option", `${w.business_name} (${w.business_type})`);
      opt.value = w.id;
      workspaceSelect.appendChild(opt);
    });
    if (workspaces.length) {
      if (!workspaces.some((w) => w.id === activeWorkspaceId)) {
        activeWorkspaceId = workspaces[0].id;
      }
      workspaceSelect.value = activeWorkspaceId;
    } else {
      activeWorkspaceId = null;
    }
    await refreshWorkspaceData();
  }

  workspaceSelect.addEventListener("change", async () => {
    activeWorkspaceId = workspaceSelect.value;
    await refreshWorkspaceData();
  });

  document.getElementById("btn-new-workspace").addEventListener("click", () => {
    populateBuilder(null);
    switchTab("builder");
  });

  document.getElementById("btn-empty-create").addEventListener("click", () => {
    populateBuilder(null);
    switchTab("builder");
  });

  document.getElementById("btn-add-svc").addEventListener("click", () => addServiceRow());
  document.getElementById("btn-add-faq").addEventListener("click", () => addFaqRow());
  document.getElementById("btn-refresh-bookings").addEventListener("click", () => {
    if (activeWorkspaceId) loadBookings(activeWorkspaceId);
  });
  document.getElementById("btn-refresh-calls").addEventListener("click", () => {
    if (activeWorkspaceId) loadCalls(activeWorkspaceId);
  });

  document.getElementById("btn-copy-link").addEventListener("click", () => {
    navigator.clipboard.writeText(shareLink.value).then(() => showToast("Live link copied!"));
  });

  document.getElementById("btn-logout").addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.href = "/";
  });

  document.getElementById("builder-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    builderError.textContent = "";

    const hours = { "mon-sat": document.getElementById("b-hours-wk").value.trim() };
    const sunHours = document.getElementById("b-hours-sun").value.trim();
    if (sunHours) hours["sun"] = sunHours;

    const services = Array.from(servicesBox.children).map((row) => ({
      name: row.querySelector('[data-field="name"]').value.trim(),
      duration_minutes: Number(row.querySelector('[data-field="duration"]').value),
      price_inr: Number(row.querySelector('[data-field="price"]').value),
    })).filter((s) => s.name);

    const faqs = Array.from(faqsBox.children).map((row) => ({
      question: row.querySelector('[data-field="q"]').value.trim(),
      answer: row.querySelector('[data-field="a"]').value.trim(),
    })).filter((f) => f.question && f.answer);

    if (!services.length) {
      builderError.textContent = "Add at least one service.";
      return;
    }

    const payload = {
      config: {
        business: {
          name: document.getElementById("b-name").value.trim(),
          type: document.getElementById("b-type").value,
          timezone: document.getElementById("b-tz").value.trim(),
          languages: document.getElementById("b-langs").value.split(",").map((s) => s.trim()).filter(Boolean),
          hours,
        },
        services,
        faqs,
        handoff_message: document.getElementById("b-handoff").value.trim(),
        tone: document.getElementById("b-tone").value.trim(),
      },
      voice_settings: {
        pipeline: document.getElementById("b-pipeline").value,
        voice: document.getElementById("b-voice").value.trim() || "Aoede",
      },
    };

    try {
      let res;
      if (creatingNew || !activeWorkspaceId) {
        res = await api("/api/workspaces", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        activeWorkspaceId = res.workspace.id;
        showToast("Receptionist created!");
      } else {
        res = await api(`/api/workspaces/${encodeURIComponent(activeWorkspaceId)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        showToast("Receptionist updated!");
      }
      await loadAll();
      switchTab("overview");
    } catch (err) {
      builderError.textContent = err.message;
    }
  });

  btnDeleteWs.addEventListener("click", async () => {
    if (!activeWorkspaceId) return;
    if (!window.confirm("Delete this receptionist workspace? Existing appointments remain safely in the database.")) return;
    await api(`/api/workspaces/${encodeURIComponent(activeWorkspaceId)}`, { method: "DELETE" });
    showToast("Workspace deleted.");
    activeWorkspaceId = null;
    await loadAll();
    switchTab("overview");
  });

  loadAll().catch(() => {});
})();
