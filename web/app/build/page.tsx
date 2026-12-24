"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AnimatePresence, motion } from "framer-motion";
import { ArrowLeft, ArrowRight, Check, Plus, Trash2, X } from "lucide-react";
import Nav from "@/components/Nav";
import { api, type AuthUser, type PublicContext, type ServiceItem, type Workspace } from "@/lib/api";

type Draft = {
  name: string;
  type: string;
  timezone: string;
  languages: string;
  hoursWeek: string;
  hoursSun: string;
  pipeline: string;
  voice: string;
  tone: string;
  handoff: string;
  services: ServiceItem[];
};

const EMPTY_DRAFT: Draft = {
  name: "",
  type: "clinic",
  timezone: "Asia/Kolkata",
  languages: "en, hi",
  hoursWeek: "09:00-19:00",
  hoursSun: "10:00-14:00",
  pipeline: "gemini_live",
  voice: "Aoede",
  tone: "Warm, concise, helpful front-desk receptionist. Speak in 1 to 2 short sentences.",
  handoff: "I will have a team member call you right back. May I note your name and phone number?",
  services: [{ name: "General Consultation", duration_minutes: 30, price_inr: 500 }],
};

const TYPE_OPTIONS = ["dental clinic", "plumbing service", "hair salon", "auto repair shop", "real estate agency", "restaurant", "customer support desk", "other"];

function draftFromContext(ctx: PublicContext): Draft {
  const weekKey = Object.keys(ctx.hours).find((k) => k !== "sun") || "mon-sat";
  const weekVal = ctx.hours[weekKey] || "09:00-19:00";
  return {
    name: ctx.name,
    type: ctx.type,
    timezone: ctx.timezone || "Asia/Kolkata",
    languages: (ctx.languages || ["en"]).join(", "),
    hoursWeek: weekVal,
    hoursSun: ctx.hours.sun || "",
    pipeline: "gemini_live",
    voice: "Aoede",
    tone: ctx.tone || EMPTY_DRAFT.tone,
    handoff: ctx.handoff_message || EMPTY_DRAFT.handoff,
    services: (ctx.services || []).map((s) => ({ ...s })),
  };
}

function draftFromWorkspace(ws: Workspace): Draft {
  const hours = ws.config.business.hours || {};
  const weekKey = Object.keys(hours).find((k) => k !== "sun") || "mon-sat";
  return {
    name: ws.config.business.name,
    type: ws.config.business.type,
    timezone: ws.config.business.timezone,
    languages: (ws.config.business.languages || ["en"]).join(", "),
    hoursWeek: hours[weekKey] || "09:00-19:00",
    hoursSun: hours.sun || "",
    pipeline: ws.voice_settings?.pipeline || "gemini_live",
    voice: ws.voice_settings?.voice || "Aoede",
    tone: ws.config.tone,
    handoff: ws.config.handoff_message,
    services: (ws.config.services || []).map((s) => ({ ...s })),
  };
}

function draftToPayload(d: Draft) {
  const hours: Record<string, string> = { "mon-sat": d.hoursWeek.trim() || "09:00-19:00" };
  if (d.hoursSun.trim()) hours.sun = d.hoursSun.trim();
  return {
    config: {
      business: {
        name: d.name.trim() || "My Business",
        type: d.type,
        timezone: d.timezone.trim() || "Asia/Kolkata",
        languages: d.languages.split(",").map((s) => s.trim()).filter(Boolean),
        hours,
      },
      services: d.services.filter((s) => s.name.trim()),
      faqs: [],
      handoff_message: d.handoff.trim(),
      tone: d.tone.trim(),
    },
    voice_settings: { pipeline: d.pipeline, voice: d.voice.trim() || "Aoede" },
  };
}

export default function BuildPage() {
  const router = useRouter();
  const [step, setStep] = useState(1);
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [contexts, setContexts] = useState<PublicContext[]>([]);
  const [search, setSearch] = useState("");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [gateOpen, setGateOpen] = useState(false);
  const [authMode, setAuthMode] = useState<"register" | "login">("register");
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [password, setPassword] = useState("");
  const [authError, setAuthError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  // Initial load: contexts + auth state + optional template/workspace prefill.
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const ctxRes = await api.contexts();
        if (alive) setContexts(ctxRes.contexts);
      } catch {
        /* backend offline: builder still works with manual entry */
      }
      try {
        const me = await api.me();
        if (!alive) return;
        setUser(me.authenticated ? me.user : null);
        if (me.authenticated) {
          const wsRes = await api.workspaces();
          if (alive) setWorkspaces(wsRes.workspaces);
        }
      } catch {
        /* ignore */
      } finally {
        if (alive) setAuthChecked(true);
      }
      const params = new URLSearchParams(window.location.search);
      const tpl = params.get("template");
      const wsId = params.get("workspace");
      if (tpl) {
        try {
          const res = await fetch(`/api/contexts`).then((r) => r.json());
          const ctx = (res.contexts || []).find((c: PublicContext) => c.id === tpl);
          if (ctx && alive) {
            setDraft(draftFromContext(ctx));
            setStep(2);
          }
        } catch {
          /* ignore */
        }
      } else if (wsId) {
        try {
          const me = await api.me();
          if (me.authenticated) {
            const wsRes = await api.workspaces();
            const found = wsRes.workspaces.find((w) => w.id === wsId);
            if (found && alive) {
              setWorkspaces(wsRes.workspaces);
              setEditingId(found.id);
              setDraft(draftFromWorkspace(found));
              setStep(2);
            }
          }
        } catch {
          /* ignore */
        }
      }
    })();
    return () => {
      alive = false;
    };
  }, []);

  const filteredContexts = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return contexts;
    return contexts.filter((c) => [c.name, c.type, c.id].some((s) => s.toLowerCase().includes(q)));
  }, [contexts, search]);

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft((d) => ({ ...d, [key]: value }));

  const updateService = (idx: number, patch: Partial<ServiceItem>) =>
    setDraft((d) => ({ ...d, services: d.services.map((s, i) => (i === idx ? { ...s, ...patch } : s)) }));

  const addService = () =>
    setDraft((d) => ({ ...d, services: [...d.services, { name: "", duration_minutes: 30, price_inr: 500 }] }));

  const removeService = (idx: number) =>
    setDraft((d) => ({ ...d, services: d.services.filter((_, i) => i !== idx) }));

  const validateStep = (s: number): string => {
    if (s === 1 && !draft.name.trim()) return "Enter your business name to continue.";
    if (s === 2) {
      if (!draft.services.some((x) => x.name.trim())) return "Add at least one service.";
      if (!/^\d{2}:\d{2}-\d{2}:\d{2}$/.test(draft.hoursWeek.trim())) return "Hours must look like 09:00-19:00.";
      if (draft.hoursSun.trim() && !/^\d{2}:\d{2}-\d{2}:\d{2}$/.test(draft.hoursSun.trim()))
        return "Sunday hours must look like 10:00-14:00.";
    }
    return "";
  };

  const goNext = () => {
    const err = validateStep(step);
    if (err) {
      setError(err);
      return;
    }
    setError("");
    setStep((s) => Math.min(3, s + 1));
  };

  const saveWorkspace = async () => {
    setBusy(true);
    setError("");
    try {
      const payload = draftToPayload(draft);
      if (editingId) {
        await api.updateWorkspace(editingId, payload.config, payload.voice_settings);
      } else {
        const res = await api.createWorkspace(payload.config, payload.voice_settings);
        setEditingId(res.workspace.id);
      }
      router.push("/admin");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save your receptionist.");
      setBusy(false);
    }
  };

  const handlePublish = async () => {
    const err = validateStep(1) || validateStep(2);
    if (err) {
      setError(err);
      setStep(err.includes("service") || err.includes("Hours") ? 2 : 1);
      return;
    }
    if (!user) {
      setGateOpen(true);
      return;
    }
    await saveWorkspace();
  };

  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError("");
    setBusy(true);
    try {
      if (authMode === "register") {
        const res = await api.register(email.trim(), fullName.trim(), password);
        setUser(res.user);
      } else {
        const res = await api.login(email.trim(), password);
        setUser(res.user);
      }
      setGateOpen(false);
      await saveWorkspace();
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Authentication failed.");
      setBusy(false);
    }
  };

  return (
    <>
      <Nav />
      <main className="mx-auto w-full max-w-[1100px] px-4 pb-24 pt-32 sm:pt-36">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="display-tight text-[clamp(2.4rem,5.5vw,4rem)] text-ink">
              {editingId ? "Edit your receptionist" : "Build your receptionist"}
            </h1>
            <p className="mt-3 max-w-[52ch] text-[15px] leading-[1.5] text-muted">
              Explore freely as a guest. You only need an account when you&rsquo;re ready to save and open
              your dashboard.
            </p>
          </div>
          {user && workspaces.length > 0 && (
            <Link href="/admin" className="rounded-btn border border-line bg-white px-4 py-2.5 text-[13.5px] font-medium text-ink hover:bg-surface">
              Back to dashboard
            </Link>
          )}
        </div>

        {/* Stepper */}
        <ol className="mt-10 flex flex-wrap items-center gap-2 font-mono text-[12px] uppercase tracking-[0.05em]">
          {[
            { n: 1, label: "Business" },
            { n: 2, label: "Services & Hours" },
            { n: 3, label: "Voice & Tone" },
          ].map((s, i) => {
            const active = step === s.n;
            const done = step > s.n;
            return (
              <li key={s.n} className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setStep(s.n)}
                  className={`flex items-center gap-2 rounded-full px-3.5 py-2 transition-colors ${
                    active ? "bg-ink text-canvas" : done ? "bg-surface text-ink" : "border border-line text-muted hover:text-ink"
                  }`}
                >
                  <span className="flex h-5 w-5 items-center justify-center rounded-full border border-current text-[10.5px]">
                    {done ? <Check size={11} strokeWidth={2.2} /> : s.n}
                  </span>
                  {s.label}
                </button>
                {i < 2 && <span className="h-px w-6 bg-line" aria-hidden="true" />}
              </li>
            );
          })}
        </ol>

        <div className="panel mt-6 p-6 sm:p-8">
          <AnimatePresence mode="wait" initial={false}>
            {step === 1 && (
              <motion.div
                key="step1"
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -8 }}
                transition={{ duration: 0.2 }}
              >
                <h2 className="font-display text-[26px] font-medium tracking-[-0.03em]">Pick a starting point</h2>
                <p className="mt-1.5 text-[14px] text-muted">
                  Choose a template to pre-fill services, hours and tone, or start from scratch below.
                </p>

                <label className="relative mt-5 block max-w-[380px]">
                  <span className="sr-only">Search templates</span>
                  <input
                    type="search"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="Search industries (dental, salon, auto…)"
                    className="h-10 w-full rounded-input border border-line bg-canvas px-3.5 text-[14px] outline-none focus:border-ink"
                  />
                </label>

                <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  {filteredContexts.map((c) => (
                    <button
                      key={c.id}
                      type="button"
                      onClick={() => {
                        setDraft(draftFromContext(c));
                        setEditingId(null);
                        setError("");
                      }}
                      className={`rounded-[20px] border p-4 text-left transition-colors ${
                        draft.name === c.name ? "border-ink bg-surface" : "border-line bg-canvas hover:border-[#BDBDBD]"
                      }`}
                    >
                      <div className="font-display text-[17px] font-medium tracking-[-0.02em]">{c.name}</div>
                      <div className="mt-0.5 text-[12.5px] capitalize text-muted">{c.type}</div>
                      <div className="mt-2 font-mono text-[11px] text-[#6B6B6B]">{c.services.length} services</div>
                    </button>
                  ))}
                  {filteredContexts.length === 0 && (
                    <p className="text-[13.5px] text-muted">No template matches. Fill in your own details below.</p>
                  )}
                </div>

                <div className="mt-8 grid gap-4 sm:grid-cols-2">
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink">
                    Business name
                    <input
                      type="text"
                      value={draft.name}
                      onChange={(e) => set("name", e.target.value)}
                      placeholder="e.g. City Dental Studio"
                      className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14.5px] font-normal outline-none focus:border-ink"
                    />
                  </label>
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink">
                    Business category
                    <select
                      value={draft.type}
                      onChange={(e) => set("type", e.target.value)}
                      className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14.5px] font-normal outline-none focus:border-ink"
                    >
                      {TYPE_OPTIONS.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
              </motion.div>
            )}

            {step === 2 && (
              <motion.div
                key="step2"
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -8 }}
                transition={{ duration: 0.2 }}
              >
                <div className="flex flex-wrap items-end justify-between gap-3">
                  <div>
                    <h2 className="font-display text-[26px] font-medium tracking-[-0.03em]">Services, pricing &amp; hours</h2>
                    <p className="mt-1.5 text-[14px] text-muted">What can callers book, and when are you open?</p>
                  </div>
                  <button
                    type="button"
                    onClick={addService}
                    className="inline-flex items-center gap-1.5 rounded-full border border-line bg-canvas px-3.5 py-2 text-[13px] font-medium hover:bg-surface"
                  >
                    <Plus size={14} strokeWidth={2} /> Add service
                  </button>
                </div>

                <div className="mt-5 space-y-2.5">
                  {draft.services.map((s, i) => (
                    <div key={i} className="grid grid-cols-[1fr_88px_104px_36px] items-center gap-2">
                      <input
                        type="text"
                        value={s.name}
                        onChange={(e) => updateService(i, { name: e.target.value })}
                        placeholder="Service name"
                        aria-label={`Service ${i + 1} name`}
                        className="h-10 rounded-input border border-line bg-canvas px-3 text-[14px] outline-none focus:border-ink"
                      />
                      <input
                        type="number"
                        min={5}
                        value={s.duration_minutes}
                        onChange={(e) => updateService(i, { duration_minutes: Number(e.target.value) })}
                        aria-label={`Service ${i + 1} duration in minutes`}
                        className="h-10 rounded-input border border-line bg-canvas px-3 text-[14px] outline-none focus:border-ink"
                      />
                      <input
                        type="number"
                        min={0}
                        value={s.price_inr}
                        onChange={(e) => updateService(i, { price_inr: Number(e.target.value) })}
                        aria-label={`Service ${i + 1} price in INR`}
                        className="h-10 rounded-input border border-line bg-canvas px-3 text-[14px] outline-none focus:border-ink"
                      />
                      <button
                        type="button"
                        onClick={() => removeService(i)}
                        aria-label={`Remove service ${i + 1}`}
                        className="flex h-10 w-9 items-center justify-center rounded-input border border-line text-muted hover:border-[#BDBDBD] hover:text-ink"
                      >
                        <Trash2 size={15} strokeWidth={1.8} />
                      </button>
                    </div>
                  ))}
                </div>
                <div className="mt-1.5 grid grid-cols-[1fr_88px_104px_36px] gap-2 font-mono text-[10.5px] uppercase tracking-[0.04em] text-[#6B6B6B]">
                  <span>Name</span>
                  <span>Minutes</span>
                  <span>INR</span>
                  <span />
                </div>

                <div className="mt-7 grid gap-4 sm:grid-cols-3">
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink">
                    Mon–Sat hours
                    <input
                      type="text"
                      value={draft.hoursWeek}
                      onChange={(e) => set("hoursWeek", e.target.value)}
                      placeholder="09:00-19:00"
                      className="h-11 rounded-input border border-line bg-canvas px-3.5 font-mono text-[13.5px] font-normal outline-none focus:border-ink"
                    />
                  </label>
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink">
                    Sunday hours (optional)
                    <input
                      type="text"
                      value={draft.hoursSun}
                      onChange={(e) => set("hoursSun", e.target.value)}
                      placeholder="10:00-14:00"
                      className="h-11 rounded-input border border-line bg-canvas px-3.5 font-mono text-[13.5px] font-normal outline-none focus:border-ink"
                    />
                  </label>
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink">
                    Timezone
                    <input
                      type="text"
                      value={draft.timezone}
                      onChange={(e) => set("timezone", e.target.value)}
                      className="h-11 rounded-input border border-line bg-canvas px-3.5 font-mono text-[13.5px] font-normal outline-none focus:border-ink"
                    />
                  </label>
                </div>
              </motion.div>
            )}

            {step === 3 && (
              <motion.div
                key="step3"
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -8 }}
                transition={{ duration: 0.2 }}
              >
                <h2 className="font-display text-[26px] font-medium tracking-[-0.03em]">Voice &amp; greeting tone</h2>
                <p className="mt-1.5 text-[14px] text-muted">How should your receptionist sound and hand off tricky calls?</p>

                <div className="mt-6 grid gap-4 sm:grid-cols-2">
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink">
                    Voice pipeline
                    <select
                      value={draft.pipeline}
                      onChange={(e) => set("pipeline", e.target.value)}
                      className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14.5px] font-normal outline-none focus:border-ink"
                    >
                      <option value="gemini_live">Gemini Live (speech-to-speech)</option>
                      <option value="deepgram_gemini">Deepgram + Gemini Flash</option>
                      <option value="modular_sarvam">Sarvam modular (Indic languages)</option>
                      <option value="local_ai">Local AI (offline)</option>
                      <option value="stage_cloud">Cloud pipeline (stage-wise)</option>
                      <option value="offline_mock">Offline demo (mock)</option>
                    </select>
                  </label>
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink">
                    Preferred voice
                    <input
                      type="text"
                      value={draft.voice}
                      onChange={(e) => set("voice", e.target.value)}
                      placeholder="Aoede / priya"
                      className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14.5px] font-normal outline-none focus:border-ink"
                    />
                  </label>
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink sm:col-span-2">
                    Languages (comma-separated)
                    <input
                      type="text"
                      value={draft.languages}
                      onChange={(e) => set("languages", e.target.value)}
                      className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14.5px] font-normal outline-none focus:border-ink"
                    />
                  </label>
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink sm:col-span-2">
                    Tone &amp; persona
                    <textarea
                      value={draft.tone}
                      onChange={(e) => set("tone", e.target.value)}
                      rows={3}
                      className="rounded-input border border-line bg-canvas px-3.5 py-3 text-[14.5px] font-normal leading-[1.5] outline-none focus:border-ink"
                    />
                  </label>
                  <label className="flex flex-col gap-1.5 text-[13.5px] font-medium text-ink sm:col-span-2">
                    Handoff message (when a caller needs a human)
                    <textarea
                      value={draft.handoff}
                      onChange={(e) => set("handoff", e.target.value)}
                      rows={2}
                      className="rounded-input border border-line bg-canvas px-3.5 py-3 text-[14.5px] font-normal leading-[1.5] outline-none focus:border-ink"
                    />
                  </label>
                </div>
              </motion.div>
            )}
          </AnimatePresence>

          {error && (
            <p role="alert" className="mt-5 rounded-[12px] bg-[#FDECEC] px-3.5 py-2.5 text-[13.5px] text-[#8F1D1D]">
              {error}
            </p>
          )}

          <div className="mt-8 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-5">
            <button
              type="button"
              onClick={() => setStep((s) => Math.max(1, s - 1))}
              disabled={step === 1}
              className="inline-flex items-center gap-2 rounded-btn px-4 py-2.5 text-[14px] font-medium text-ink hover:bg-surface disabled:opacity-35"
            >
              <ArrowLeft size={15} strokeWidth={1.9} /> Back
            </button>

            {step < 3 ? (
              <button
                type="button"
                onClick={goNext}
                className="inline-flex items-center gap-2 rounded-btn bg-ink px-5 py-3 text-[14px] font-medium text-canvas transition-transform hover:-translate-y-px"
              >
                Continue <ArrowRight size={15} strokeWidth={1.9} />
              </button>
            ) : (
              <button
                type="button"
                onClick={handlePublish}
                disabled={busy}
                className="inline-flex items-center gap-2 rounded-btn bg-ink px-5 py-3 text-[14px] font-medium text-canvas transition-transform hover:-translate-y-px disabled:opacity-60"
              >
                {busy ? "Saving…" : "Launch & Open My Dashboard"}
                <ArrowRight size={15} strokeWidth={1.9} />
              </button>
            )}
          </div>
        </div>
      </main>

      {/* Account gate modal */}
      <AnimatePresence>
        {gateOpen && (
          <motion.div
            className="fixed inset-0 z-[70] flex items-center justify-center bg-[rgba(15,15,15,0.45)] p-4 backdrop-blur-sm"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={(e) => {
              if (e.target === e.currentTarget) setGateOpen(false);
            }}
            role="dialog"
            aria-modal="true"
            aria-label="Create an account to save your receptionist"
          >
            <motion.div
              className="w-full max-w-[440px] rounded-[32px] border border-line bg-canvas p-7 shadow-[0_30px_80px_rgba(15,15,15,0.25)]"
              initial={{ y: 20, opacity: 0, scale: 0.98 }}
              animate={{ y: 0, opacity: 1, scale: 1 }}
              exit={{ y: 14, opacity: 0, scale: 0.98 }}
              transition={{ type: "spring", stiffness: 380, damping: 32 }}
            >
              <div className="flex items-start justify-between gap-4">
                <div>
                  <h2 className="font-display text-[24px] font-medium tracking-[-0.03em]">Save your receptionist</h2>
                  <p className="mt-1.5 text-[13.5px] leading-[1.45] text-muted">
                    Create an account to save “{draft.name || "your receptionist"}”, get your live link, and
                    unlock your dashboard.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setGateOpen(false)}
                  aria-label="Close"
                  className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-line bg-white hover:bg-surface"
                >
                  <X size={16} strokeWidth={1.9} />
                </button>
              </div>

              <div className="mt-5 flex gap-1 rounded-full bg-surface p-1">
                {(["register", "login"] as const).map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => {
                      setAuthMode(m);
                      setAuthError("");
                    }}
                    className={`flex-1 rounded-full px-3 py-2 text-[13px] font-medium transition-colors ${
                      authMode === m ? "bg-ink text-canvas" : "text-muted hover:text-ink"
                    }`}
                  >
                    {m === "register" ? "Create Account" : "Sign In"}
                  </button>
                ))}
              </div>

              <form onSubmit={handleAuthSubmit} className="mt-4 flex flex-col gap-3">
                {authMode === "register" && (
                  <label className="flex flex-col gap-1 text-[12.5px] font-medium text-ink">
                    Full name
                    <input
                      type="text"
                      required
                      value={fullName}
                      onChange={(e) => setFullName(e.target.value)}
                      placeholder="Your name"
                      className="h-11 rounded-input border border-line bg-white px-3.5 text-[14px] font-normal outline-none focus:border-ink"
                    />
                  </label>
                )}
                <label className="flex flex-col gap-1 text-[12.5px] font-medium text-ink">
                  Email
                  <input
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="owner@yourbusiness.com"
                    className="h-11 rounded-input border border-line bg-white px-3.5 text-[14px] font-normal outline-none focus:border-ink"
                  />
                </label>
                <label className="flex flex-col gap-1 text-[12.5px] font-medium text-ink">
                  Password
                  <input
                    type="password"
                    required
                    minLength={6}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="At least 6 characters"
                    className="h-11 rounded-input border border-line bg-white px-3.5 text-[14px] font-normal outline-none focus:border-ink"
                  />
                </label>
                {authError && (
                  <p role="alert" className="rounded-[10px] bg-[#FDECEC] px-3 py-2 text-[12.5px] text-[#8F1D1D]">
                    {authError}
                  </p>
                )}
                <button
                  type="submit"
                  disabled={busy}
                  className="mt-1 h-11 rounded-btn bg-ink text-[14px] font-medium text-canvas transition-transform hover:-translate-y-px disabled:opacity-60"
                >
                  {busy ? "Please wait…" : authMode === "register" ? "Create account & launch" : "Sign in & launch"}
                </button>
              </form>
              {!authChecked && <p className="mt-3 font-mono text-[11px] text-[#6B6B6B]">Checking session…</p>}
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </>
  );
}
