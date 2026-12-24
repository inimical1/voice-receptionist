"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AnimatePresence, motion } from "framer-motion";
import {
  CalendarDays,
  ChevronDown,
  Clock,
  FileText,
  LayoutDashboard,
  LogOut,
  Phone,
  PhoneCall,
  Plus,
  Settings2,
  Trash2,
  X,
} from "lucide-react";
import Nav from "@/components/Nav";
import LiveCallModal from "@/components/LiveCallModal";
import { api, type Appointment, type AuthUser, type CallRecord, type PhoneNumber, type ServiceItem, type Workspace } from "@/lib/api";

type Tab = "overview" | "test" | "bookings" | "calls" | "config";

const TABS: Array<{ id: Tab; label: string; icon: typeof LayoutDashboard }> = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "test", label: "Live Call Test", icon: PhoneCall },
  { id: "bookings", label: "Bookings & Calendar", icon: CalendarDays },
  { id: "calls", label: "Call History & Transcripts", icon: FileText },
  { id: "config", label: "Receptionist Config", icon: Settings2 },
];

function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export default function AdminPage() {
  const router = useRouter();
  const [user, setUser] = useState<AuthUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("overview");
  const [appointments, setAppointments] = useState<Appointment[]>([]);
  const [calls, setCalls] = useState<CallRecord[]>([]);
  const [expandedCall, setExpandedCall] = useState<string | null>(null);
  const [callOpen, setCallOpen] = useState(false);
  const [online, setOnline] = useState(true);
  const [toast, setToast] = useState("");
  const [savingConfig, setSavingConfig] = useState(false);

  const [cfgName, setCfgName] = useState("");
  const [cfgType, setCfgType] = useState("");
  const [cfgTz, setCfgTz] = useState("");
  const [cfgHoursWeek, setCfgHoursWeek] = useState("");
  const [cfgHoursSun, setCfgHoursSun] = useState("");
  const [cfgTone, setCfgTone] = useState("");
  const [cfgHandoff, setCfgHandoff] = useState("");
  const [cfgPipeline, setCfgPipeline] = useState("gemini_live");
  const [cfgVoice, setCfgVoice] = useState("Aoede");
  const [cfgServices, setCfgServices] = useState<ServiceItem[]>([]);
  const [phoneNumbers, setPhoneNumbers] = useState<PhoneNumber[]>([]);
  const [phoneAreaCode, setPhoneAreaCode] = useState("");
  const [phoneBusy, setPhoneBusy] = useState(false);
  const [phoneError, setPhoneError] = useState("");

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(""), 2800);
  };

  const loadWorkspaces = useCallback(async () => {
    const res = await api.workspaces();
    setWorkspaces(res.workspaces);
    setActiveId((prev) => {
      if (prev && res.workspaces.some((w) => w.id === prev)) return prev;
      return res.workspaces[0]?.id ?? null;
    });
    return res.workspaces;
  }, []);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const me = await api.me();
        if (!alive) return;
        if (!me.authenticated) {
          router.replace("/auth");
          return;
        }
        setUser(me.user);
        await loadWorkspaces();
      } catch {
        if (alive) router.replace("/auth");
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, [router, loadWorkspaces]);

  const active = useMemo(() => workspaces.find((w) => w.id === activeId) || null, [workspaces, activeId]);

  const loadData = useCallback(async (id: string) => {
    try {
      const [apptRes, callsRes, phoneRes] = await Promise.all([
        api.appointments(id),
        api.calls(id),
        api.phoneNumbers(id).catch(() => ({ numbers: [] as PhoneNumber[] })),
      ]);
      setAppointments(apptRes.appointments);
      setCalls(callsRes.calls);
      setPhoneNumbers(phoneRes.numbers || []);
    } catch {
      /* keep previous */
    }
  }, []);

  const provisionPhone = async () => {
    if (!active) return;
    setPhoneBusy(true);
    setPhoneError("");
    try {
      const res = await api.provisionPhone(active.id, phoneAreaCode.trim());
      setPhoneNumbers((prev) => [res.number, ...prev]);
      setPhoneAreaCode("");
      showToast(`Phone number ${res.number.e164} is live.`);
    } catch (err) {
      setPhoneError(err instanceof Error ? err.message : "Could not provision a number.");
    } finally {
      setPhoneBusy(false);
    }
  };

  useEffect(() => {
    if (!activeId) {
      setAppointments([]);
      setCalls([]);
      setPhoneNumbers([]);
      return;
    }
    setPhoneError("");
    loadData(activeId);
  }, [activeId, loadData]);

  // Hydrate config editor when active workspace changes.
  useEffect(() => {
    if (!active) return;
    const b = active.config.business;
    const hours = b.hours || {};
    const weekKey = Object.keys(hours).find((k) => k !== "sun") || "mon-sat";
    setCfgName(b.name);
    setCfgType(b.type);
    setCfgTz(b.timezone);
    setCfgHoursWeek(hours[weekKey] || "09:00-19:00");
    setCfgHoursSun(hours.sun || "");
    setCfgTone(active.config.tone);
    setCfgHandoff(active.config.handoff_message);
    setCfgPipeline(active.voice_settings?.pipeline || "gemini_live");
    setCfgVoice(active.voice_settings?.voice || "Aoede");
    setCfgServices((active.config.services || []).map((s) => ({ ...s })));
  }, [active]);

  const bookedCount = appointments.filter((a) => a.status === "booked").length;
  const latencies = calls.map((c) => c.avg_response_ms).filter((v): v is number => typeof v === "number");
  const avgLatency = latencies.length ? Math.round(latencies.reduce((a, b) => a + b, 0) / latencies.length) : null;

  const saveConfig = async () => {
    if (!active) return;
    setSavingConfig(true);
    try {
      const hours: Record<string, string> = { "mon-sat": cfgHoursWeek.trim() || "09:00-19:00" };
      if (cfgHoursSun.trim()) hours.sun = cfgHoursSun.trim();
      const config = {
        ...active.config,
        business: {
          ...active.config.business,
          name: cfgName.trim() || active.business_name,
          type: cfgType.trim() || active.business_type,
          timezone: cfgTz.trim() || "Asia/Kolkata",
          hours,
        },
        services: cfgServices.filter((s) => s.name.trim()),
        tone: cfgTone.trim(),
        handoff_message: cfgHandoff.trim(),
      };
      const res = await api.updateWorkspace(active.id, config, { pipeline: cfgPipeline, voice: cfgVoice.trim() || "Aoede" });
      setWorkspaces((prev) => prev.map((w) => (w.id === res.workspace.id ? res.workspace : w)));
      showToast("Receptionist config saved.");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Save failed.");
    } finally {
      setSavingConfig(false);
    }
  };

  const cancelAppointment = async (appt: Appointment) => {
    if (!active) return;
    try {
      await api.cancelAppointment(active.id, appt.id);
      setAppointments((prev) => prev.map((a) => (a.id === appt.id ? { ...a, status: "cancelled" } : a)));
      showToast(`Cancelled booking #${appt.id}`);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Cancel failed.");
    }
  };

  const logout = async () => {
    await api.logout().catch(() => {});
    router.push("/");
  };

  const createNew = async () => {
    try {
      const res = await api.createWorkspace(
        {
          business: {
            name: "New Business",
            type: "dental clinic",
            timezone: "Asia/Kolkata",
            languages: ["en", "hi"],
            hours: { "mon-sat": "09:00-19:00", sun: "10:00-14:00" },
          },
          services: [{ name: "Consultation", duration_minutes: 30, price_inr: 500 }],
          faqs: [],
          handoff_message: "I will have a team member call you right back.",
          tone: "Warm, concise, helpful front-desk receptionist.",
        },
        { pipeline: "gemini_live", voice: "Aoede" }
      );
      await loadWorkspaces();
      setActiveId(res.workspace.id);
      setTab("config");
      showToast("New receptionist created — edit its config below.");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not create receptionist.");
    }
  };

  if (loading) {
    return (
      <>
        <Nav />
        <main className="mx-auto w-full max-w-[1180px] px-4 pt-36">
          <p className="font-mono text-[12px] uppercase tracking-[0.06em] text-muted">Loading dashboard…</p>
        </main>
      </>
    );
  }

  if (!user) return null;

  return (
    <>
      <Nav />
      <main className="mx-auto w-full max-w-[1240px] px-4 pb-20 pt-28 sm:pt-32">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="display-tight text-[clamp(2.2rem,4.5vw,3.2rem)] text-ink">Dashboard</h1>
            <p className="mt-2 text-[14px] text-muted">
              Signed in as <span className="font-medium text-ink">{user.full_name || user.email}</span>
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {workspaces.length > 0 && (
              <label className="flex items-center gap-2 rounded-full border border-line bg-white pl-3.5 pr-1">
                <span className="sr-only">Active receptionist</span>
                <select
                  value={activeId || ""}
                  onChange={(e) => setActiveId(e.target.value)}
                  className="h-10 bg-transparent pr-2 text-[13.5px] font-medium outline-none"
                >
                  {workspaces.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.business_name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button
              type="button"
              onClick={createNew}
              className="inline-flex items-center gap-1.5 rounded-full border border-line bg-white px-4 py-2.5 text-[13.5px] font-medium hover:bg-surface"
            >
              <Plus size={15} strokeWidth={2} /> New receptionist
            </button>
            <button
              type="button"
              onClick={logout}
              className="inline-flex items-center gap-1.5 rounded-full border border-line bg-white px-4 py-2.5 text-[13.5px] font-medium hover:bg-surface"
            >
              <LogOut size={15} strokeWidth={1.9} /> Sign out
            </button>
          </div>
        </div>

        {workspaces.length === 0 ? (
          <div className="panel mt-10 flex flex-col items-start gap-4 p-8">
            <h2 className="font-display text-[26px] font-medium tracking-[-0.03em]">No receptionist yet</h2>
            <p className="max-w-[48ch] text-[14.5px] leading-[1.5] text-muted">
              Build your first AI receptionist in the builder, or create a blank one to configure here.
            </p>
            <div className="flex gap-3">
              <Link href="/build" className="rounded-btn bg-ink px-5 py-3 text-[14px] font-medium text-canvas">
                Open builder
              </Link>
              <button type="button" onClick={createNew} className="rounded-btn border border-line bg-white px-5 py-3 text-[14px] font-medium">
                Create blank receptionist
              </button>
            </div>
          </div>
        ) : (
          <div className="mt-8 grid gap-5 lg:grid-cols-[240px_1fr]">
            {/* Sidebar */}
            <aside className="h-fit rounded-panel border border-line bg-white p-2 lg:sticky lg:top-24">
              <nav aria-label="Dashboard sections" className="flex flex-row gap-1 overflow-x-auto lg:flex-col">
                {TABS.map((t) => {
                  const Icon = t.icon;
                  const selected = tab === t.id;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => setTab(t.id)}
                      aria-current={selected ? "page" : undefined}
                      className={`flex shrink-0 items-center gap-2.5 rounded-[16px] px-3.5 py-2.5 text-left text-[13.5px] font-medium transition-colors ${
                        selected ? "bg-ink text-canvas" : "text-muted hover:bg-surface hover:text-ink"
                      }`}
                    >
                      <Icon size={16} strokeWidth={1.8} />
                      {t.label}
                    </button>
                  );
                })}
              </nav>
              <div className="mt-2 border-t border-line px-3.5 py-3">
                <div className="font-mono text-[10.5px] uppercase tracking-[0.05em] text-[#6B6B6B]">Active workspace</div>
                <div className="mt-1 truncate text-[13px] font-medium">{active?.business_name}</div>
                <div className="mt-0.5 truncate font-mono text-[10.5px] text-[#6B6B6B]">{active?.id}</div>
              </div>
            </aside>

            {/* Main */}
            <section className="min-w-0">
              <AnimatePresence mode="wait" initial={false}>
                <motion.div
                  key={tab}
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -6 }}
                  transition={{ duration: 0.18 }}
                >
                  {/* KPI row — always visible */}
                  <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                    <div className="panel p-5">
                      <div className="text-[12.5px] text-muted">Total calls answered</div>
                      <div className="mt-2 font-mono text-[30px] font-medium tracking-[-0.03em]">{calls.length}</div>
                    </div>
                    <div className="panel p-5">
                      <div className="text-[12.5px] text-muted">Appointments booked</div>
                      <div className="mt-2 font-mono text-[30px] font-medium tracking-[-0.03em]">{bookedCount}</div>
                    </div>
                    <div className="panel p-5">
                      <div className="text-[12.5px] text-muted">Avg. response latency</div>
                      <div className="mt-2 font-mono text-[30px] font-medium tracking-[-0.03em]">
                        {avgLatency !== null ? `${avgLatency} ms` : "—"}
                      </div>
                    </div>
                    <div className="panel flex flex-col justify-between p-5">
                      <div className="text-[12.5px] text-muted">Receptionist status</div>
                      <button
                        type="button"
                        onClick={() => setOnline((v) => !v)}
                        aria-pressed={online}
                        className="mt-2 flex w-fit items-center gap-2 rounded-full border border-line bg-canvas px-3 py-1.5 text-[13px] font-medium"
                      >
                        <span className={`h-2.5 w-2.5 rounded-full ${online ? "animate-pulse-dot bg-grass" : "bg-[#B5B5B5]"}`} aria-hidden="true" />
                        {online ? "Online" : "Offline"}
                      </button>
                    </div>
                  </div>

                  {/* Overview */}
                  {tab === "overview" && (
                    <div className="mt-5 grid gap-5">
                      <div className="panel flex flex-wrap items-center justify-between gap-4 p-6">
                        <div>
                          <h2 className="font-display text-[22px] font-medium tracking-[-0.03em]">Your live link</h2>
                          <p className="mt-1 text-[13.5px] text-muted">Share this link so callers can talk to your receptionist.</p>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <code className="rounded-input border border-line bg-canvas px-3 py-2 font-mono text-[12px]">
                            /?workspace={active?.id}#demo
                          </code>
                          <button
                            type="button"
                            onClick={() => {
                              if (active) {
                                navigator.clipboard?.writeText(`${window.location.origin}/?workspace=${active.id}`);
                                showToast("Live link copied.");
                              }
                            }}
                            className="rounded-btn bg-ink px-4 py-2.5 text-[13px] font-medium text-canvas"
                          >
                            Copy link
                          </button>
                          <button
                            type="button"
                            onClick={() => setCallOpen(true)}
                            className="inline-flex items-center gap-1.5 rounded-btn border border-line bg-white px-4 py-2.5 text-[13px] font-medium hover:bg-surface"
                          >
                            <Phone size={14} strokeWidth={1.9} /> Test My Receptionist
                          </button>
                        </div>
                      </div>


                      <div id="phone" className="panel p-6">
                        <div className="flex flex-wrap items-start justify-between gap-4">
                          <div>
                            <h2 className="font-display text-[22px] font-medium tracking-[-0.03em]">
                              Business phone number
                            </h2>
                            <p className="mt-1 max-w-[58ch] text-[13.5px] leading-[1.45] text-muted">
                              Get a real local number customers can call. Incoming calls are answered by this
                              receptionist and bookings appear here automatically.
                            </p>
                          </div>
                          {phoneNumbers.length > 0 && (
                            <span className="rounded-full bg-[#E7F4DF] px-3 py-1 font-mono text-[11px] font-medium uppercase tracking-[0.04em] text-[#2E5A1D]">
                              Live
                            </span>
                          )}
                        </div>

                        {phoneNumbers.length > 0 && (
                          <div className="mt-5 space-y-2">
                            {phoneNumbers.map((n) => (
                              <div
                                key={n.id}
                                className="flex flex-wrap items-center justify-between gap-3 rounded-[16px] border border-line bg-canvas px-4 py-3"
                              >
                                <span className="font-mono text-[16px] font-medium tracking-[-0.01em]">{n.e164}</span>
                                <span className="font-mono text-[11px] uppercase tracking-[0.04em] text-muted">
                                  {n.provider} · {n.status}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}

                        <div className="mt-5 flex flex-wrap items-end gap-2">
                          <label className="flex flex-col gap-1 text-[12.5px] font-medium text-ink">
                            Area code (optional)
                            <input
                              type="text"
                              inputMode="numeric"
                              maxLength={3}
                              value={phoneAreaCode}
                              onChange={(e) => setPhoneAreaCode(e.target.value.replace(/\D/g, ""))}
                              placeholder="e.g. 415"
                              className="h-10 w-[120px] rounded-input border border-line bg-canvas px-3 font-mono text-[13px] font-normal outline-none focus:border-ink"
                            />
                          </label>
                          <button
                            type="button"
                            onClick={provisionPhone}
                            disabled={phoneBusy}
                            className="inline-flex h-10 items-center gap-1.5 rounded-btn bg-ink px-4 text-[13px] font-medium text-canvas disabled:opacity-60"
                          >
                            <Phone size={14} strokeWidth={1.9} />
                            {phoneBusy ? "Provisioning…" : phoneNumbers.length ? "Get another number" : "Get a phone number"}
                          </button>
                        </div>
                        {phoneError && (
                          <p role="alert" className="mt-3 rounded-[12px] bg-[#FDECEC] px-3.5 py-2.5 text-[13px] leading-[1.45] text-[#8F1D1D]">
                            {phoneError}
                          </p>
                        )}
                        <p className="mt-3 font-mono text-[11px] leading-[1.5] text-[#6B6B6B]">
                          Uses Twilio. Requires TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and PUBLIC_BASE_URL in .env.
                        </p>
                      </div>

                      <div className="panel overflow-hidden">
                        <div className="flex items-center justify-between border-b border-line px-6 py-4">
                          <h2 className="font-display text-[20px] font-medium tracking-[-0.02em]">Recent bookings</h2>
                          <button type="button" onClick={() => setTab("bookings")} className="text-[13px] font-medium text-muted hover:text-ink">
                            View all
                          </button>
                        </div>
                        {appointments.length === 0 ? (
                          <p className="px-6 py-8 text-[13.5px] text-muted">No bookings yet. Share your live link or run a test call.</p>
                        ) : (
                          <ul className="divide-y divide-line">
                            {appointments.slice(0, 5).map((a) => (
                              <li key={a.id} className="flex flex-wrap items-center justify-between gap-3 px-6 py-3.5">
                                <div>
                                  <div className="text-[14px] font-medium">{a.service}</div>
                                  <div className="font-mono text-[11.5px] text-muted">
                                    {fmtDate(a.start_ts)} · {a.customer_name}
                                  </div>
                                </div>
                                <span
                                  className={`rounded-full px-2.5 py-0.5 font-mono text-[10.5px] uppercase tracking-[0.04em] ${
                                    a.status === "booked" ? "bg-[#E7F4DF] text-[#2E5A1D]" : "bg-surface text-muted"
                                  }`}
                                >
                                  {a.status}
                                </span>
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    </div>
                  )}

                  {/* Live call test */}
                  {tab === "test" && (
                    <div className="panel mt-5 flex flex-col items-start gap-4 p-7">
                      <h2 className="font-display text-[24px] font-medium tracking-[-0.03em]">Test your receptionist</h2>
                      <p className="max-w-[56ch] text-[14.5px] leading-[1.5] text-muted">
                        Open a live browser call against <span className="font-medium text-ink">{active?.business_name}</span>.
                        Ask about hours or prices, then book an appointment and watch it appear under Bookings.
                      </p>
                      <button
                        type="button"
                        onClick={() => setCallOpen(true)}
                        className="inline-flex items-center gap-2 rounded-btn bg-ink px-5 py-3 text-[14px] font-medium text-canvas"
                      >
                        <PhoneCall size={16} strokeWidth={1.9} /> Start test call
                      </button>
                    </div>
                  )}

                  {/* Bookings */}
                  {tab === "bookings" && (
                    <div className="panel mt-5 overflow-hidden">
                      <div className="flex items-center justify-between border-b border-line px-6 py-4">
                        <h2 className="font-display text-[20px] font-medium tracking-[-0.02em]">Bookings &amp; calendar</h2>
                        <button
                          type="button"
                          onClick={() => activeId && loadData(activeId)}
                          className="rounded-full border border-line px-3 py-1.5 text-[12.5px] font-medium hover:bg-surface"
                        >
                          Refresh
                        </button>
                      </div>
                      {appointments.length === 0 ? (
                        <p className="px-6 py-10 text-[13.5px] text-muted">No appointments yet.</p>
                      ) : (
                        <div className="overflow-x-auto">
                          <table className="w-full min-w-[720px] text-left text-[13px]">
                            <thead className="border-b border-line font-mono text-[10.5px] uppercase tracking-[0.05em] text-[#6B6B6B]">
                              <tr>
                                <th className="px-6 py-3 font-normal">ID</th>
                                <th className="px-4 py-3 font-normal">Service</th>
                                <th className="px-4 py-3 font-normal">When</th>
                                <th className="px-4 py-3 font-normal">Customer</th>
                                <th className="px-4 py-3 font-normal">Status</th>
                                <th className="px-6 py-3 font-normal" />
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-line">
                              {appointments.map((a) => (
                                <tr key={a.id}>
                                  <td className="px-6 py-3.5 font-mono text-[12px] text-muted">#{a.id}</td>
                                  <td className="px-4 py-3.5 font-medium">{a.service}</td>
                                  <td className="px-4 py-3.5 font-mono text-[12px]">{fmtDate(a.start_ts)}</td>
                                  <td className="px-4 py-3.5">
                                    <div>{a.customer_name}</div>
                                    <div className="font-mono text-[11px] text-muted">{a.customer_phone}</div>
                                  </td>
                                  <td className="px-4 py-3.5">
                                    <span
                                      className={`rounded-full px-2.5 py-0.5 font-mono text-[10.5px] uppercase tracking-[0.04em] ${
                                        a.status === "booked" ? "bg-[#E7F4DF] text-[#2E5A1D]" : "bg-surface text-muted"
                                      }`}
                                    >
                                      {a.status}
                                    </span>
                                  </td>
                                  <td className="px-6 py-3.5 text-right">
                                    {a.status === "booked" && (
                                      <button
                                        type="button"
                                        onClick={() => cancelAppointment(a)}
                                        className="rounded-full border border-line px-3 py-1.5 text-[12px] font-medium text-muted hover:border-[#D9A3A3] hover:text-[#8F1D1D]"
                                      >
                                        Cancel
                                      </button>
                                    )}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>
                  )}

                  {/* Calls */}
                  {tab === "calls" && (
                    <div className="panel mt-5 overflow-hidden">
                      <div className="flex items-center justify-between border-b border-line px-6 py-4">
                        <h2 className="font-display text-[20px] font-medium tracking-[-0.02em]">Call history &amp; transcripts</h2>
                        <button
                          type="button"
                          onClick={() => activeId && loadData(activeId)}
                          className="rounded-full border border-line px-3 py-1.5 text-[12.5px] font-medium hover:bg-surface"
                        >
                          Refresh
                        </button>
                      </div>
                      {calls.length === 0 ? (
                        <p className="px-6 py-10 text-[13.5px] text-muted">No calls recorded for this receptionist yet.</p>
                      ) : (
                        <ul className="divide-y divide-line">
                          {calls.map((c) => {
                            const open = expandedCall === c.call_id;
                            return (
                              <li key={c.call_id}>
                                <button
                                  type="button"
                                  onClick={() => setExpandedCall(open ? null : c.call_id)}
                                  aria-expanded={open}
                                  className="flex w-full flex-wrap items-center justify-between gap-3 px-6 py-4 text-left hover:bg-canvas"
                                >
                                  <div className="flex items-center gap-3">
                                    <span className="flex h-9 w-9 items-center justify-center rounded-full bg-surface">
                                      <Phone size={15} strokeWidth={1.8} />
                                    </span>
                                    <div>
                                      <div className="font-mono text-[12.5px] font-medium">{c.call_id}</div>
                                      <div className="font-mono text-[11px] text-muted">
                                        {fmtDate(c.started_at)} · {c.duration_s}s · {c.turn_count} turns
                                      </div>
                                    </div>
                                  </div>
                                  <div className="flex items-center gap-3">
                                    <span className="font-mono text-[11.5px] text-muted">
                                      {c.avg_response_ms ? `${Math.round(c.avg_response_ms)} ms` : "—"}
                                    </span>
                                    <span
                                      className={`rounded-full px-2.5 py-0.5 font-mono text-[10.5px] uppercase tracking-[0.04em] ${
                                        c.status === "active" ? "bg-[#E7F4DF] text-[#2E5A1D]" : "bg-surface text-muted"
                                      }`}
                                    >
                                      {c.status}
                                    </span>
                                    <ChevronDown size={16} strokeWidth={1.8} className={`transition-transform ${open ? "rotate-180" : ""}`} />
                                  </div>
                                </button>
                                {open && (
                                  <div className="border-t border-line bg-canvas px-6 py-5">
                                    <div className="grid gap-5 md:grid-cols-[1.4fr_1fr]">
                                      <div>
                                        <h3 className="font-mono text-[10.5px] uppercase tracking-[0.05em] text-[#6B6B6B]">Transcript</h3>
                                        <div className="mt-2.5 space-y-2">
                                          {(c.transcript || []).length === 0 && (
                                            <p className="text-[13px] text-muted">No transcript lines captured.</p>
                                          )}
                                          {(c.transcript || []).map((t, i) => (
                                            <div
                                              key={i}
                                              className={`rounded-[14px] px-3.5 py-2.5 font-mono text-[12px] leading-relaxed ${
                                                t.role === "user" ? "bg-[#F6EFC9] text-ink" : "bg-white border border-line text-ink"
                                              }`}
                                            >
                                              <span className="mr-2 font-medium uppercase tracking-[0.04em] text-[10px] text-muted">
                                                {t.role}
                                              </span>
                                              {t.text}
                                            </div>
                                          ))}
                                        </div>
                                      </div>
                                      <div>
                                        <h3 className="font-mono text-[10.5px] uppercase tracking-[0.05em] text-[#6B6B6B]">Tools &amp; actions</h3>
                                        <div className="mt-2.5 space-y-2">
                                          {(c.tools_used || []).length === 0 && (
                                            <p className="text-[13px] text-muted">No tools executed.</p>
                                          )}
                                          {(c.tools_used || []).map((t, i) => (
                                            <div key={i} className="rounded-[14px] border border-line bg-white px-3.5 py-2.5 text-[12.5px]">
                                              <span className={`mr-2 font-mono text-[10.5px] uppercase ${t.ok ? "text-[#2E5A1D]" : "text-[#8F1D1D]"}`}>
                                                {t.name}
                                              </span>
                                              {t.summary}
                                            </div>
                                          ))}
                                          {c.handoff_summary && (
                                            <div className="rounded-[14px] border border-[#E5D9A0] bg-[#FBF6DD] px-3.5 py-2.5 text-[12.5px]">
                                              Handoff: {c.handoff_summary}
                                            </div>
                                          )}
                                        </div>
                                      </div>
                                    </div>
                                  </div>
                                )}
                              </li>
                            );
                          })}
                        </ul>
                      )}
                    </div>
                  )}

                  {/* Config */}
                  {tab === "config" && (
                    <div className="panel mt-5 p-6 sm:p-7">
                      <h2 className="font-display text-[24px] font-medium tracking-[-0.03em]">Receptionist config</h2>
                      <p className="mt-1.5 text-[13.5px] text-muted">Business info, hours, and voice pipeline settings.</p>

                      <div className="mt-6 grid gap-4 sm:grid-cols-2">
                        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
                          Business name
                          <input
                            type="text"
                            value={cfgName}
                            onChange={(e) => setCfgName(e.target.value)}
                            className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14px] font-normal outline-none focus:border-ink"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
                          Business type
                          <input
                            type="text"
                            value={cfgType}
                            onChange={(e) => setCfgType(e.target.value)}
                            className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14px] font-normal outline-none focus:border-ink"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
                          Mon–Sat hours
                          <input
                            type="text"
                            value={cfgHoursWeek}
                            onChange={(e) => setCfgHoursWeek(e.target.value)}
                            className="h-11 rounded-input border border-line bg-canvas px-3.5 font-mono text-[13px] font-normal outline-none focus:border-ink"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
                          Sunday hours
                          <input
                            type="text"
                            value={cfgHoursSun}
                            onChange={(e) => setCfgHoursSun(e.target.value)}
                            placeholder="Leave blank if closed"
                            className="h-11 rounded-input border border-line bg-canvas px-3.5 font-mono text-[13px] font-normal outline-none focus:border-ink"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
                          Timezone
                          <input
                            type="text"
                            value={cfgTz}
                            onChange={(e) => setCfgTz(e.target.value)}
                            className="h-11 rounded-input border border-line bg-canvas px-3.5 font-mono text-[13px] font-normal outline-none focus:border-ink"
                          />
                        </label>
                        <div className="grid grid-cols-2 gap-3">
                          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
                            Pipeline
                            <select
                              value={cfgPipeline}
                              onChange={(e) => setCfgPipeline(e.target.value)}
                              className="h-11 rounded-input border border-line bg-canvas px-3 text-[13.5px] font-normal outline-none focus:border-ink"
                            >
                              <option value="gemini_live">Gemini Live</option>
                              <option value="deepgram_gemini">Deepgram + Gemini</option>
                              <option value="modular_sarvam">Sarvam modular</option>
                              <option value="local_ai">Local AI</option>
                              <option value="stage_cloud">Stage-wise cloud</option>
                              <option value="offline_mock">Offline mock</option>
                            </select>
                          </label>
                          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
                            Voice
                            <input
                              type="text"
                              value={cfgVoice}
                              onChange={(e) => setCfgVoice(e.target.value)}
                              className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[13.5px] font-normal outline-none focus:border-ink"
                            />
                          </label>
                        </div>
                      </div>

                      <div className="mt-6">
                        <div className="flex items-center justify-between">
                          <h3 className="text-[13.5px] font-medium">Services &amp; pricing</h3>
                          <button
                            type="button"
                            onClick={() => setCfgServices((s) => [...s, { name: "", duration_minutes: 30, price_inr: 500 }])}
                            className="inline-flex items-center gap-1.5 rounded-full border border-line bg-canvas px-3 py-1.5 text-[12.5px] font-medium"
                          >
                            <Plus size={13} strokeWidth={2} /> Add
                          </button>
                        </div>
                        <div className="mt-3 space-y-2">
                          {cfgServices.map((s, i) => (
                            <div key={i} className="grid grid-cols-[1fr_88px_104px_36px] gap-2">
                              <input
                                type="text"
                                value={s.name}
                                aria-label={`Service ${i + 1} name`}
                                onChange={(e) => setCfgServices((prev) => prev.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)))}
                                placeholder="Service name"
                                className="h-10 rounded-input border border-line bg-canvas px-3 text-[13.5px] outline-none focus:border-ink"
                              />
                              <input
                                type="number"
                                min={5}
                                value={s.duration_minutes}
                                aria-label={`Service ${i + 1} duration`}
                                onChange={(e) => setCfgServices((prev) => prev.map((x, j) => (j === i ? { ...x, duration_minutes: Number(e.target.value) } : x)))}
                                className="h-10 rounded-input border border-line bg-canvas px-3 font-mono text-[13px] outline-none focus:border-ink"
                              />
                              <input
                                type="number"
                                min={0}
                                value={s.price_inr}
                                aria-label={`Service ${i + 1} price`}
                                onChange={(e) => setCfgServices((prev) => prev.map((x, j) => (j === i ? { ...x, price_inr: Number(e.target.value) } : x)))}
                                className="h-10 rounded-input border border-line bg-canvas px-3 font-mono text-[13px] outline-none focus:border-ink"
                              />
                              <button
                                type="button"
                                aria-label={`Remove service ${i + 1}`}
                                onClick={() => setCfgServices((prev) => prev.filter((_, j) => j !== i))}
                                className="flex h-10 w-9 items-center justify-center rounded-input border border-line text-muted hover:text-ink"
                              >
                                <Trash2 size={15} strokeWidth={1.8} />
                              </button>
                            </div>
                          ))}
                        </div>
                      </div>

                      <div className="mt-6 grid gap-4">
                        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
                          Tone &amp; persona
                          <textarea
                            value={cfgTone}
                            onChange={(e) => setCfgTone(e.target.value)}
                            rows={2}
                            className="rounded-input border border-line bg-canvas px-3.5 py-3 text-[14px] font-normal leading-[1.5] outline-none focus:border-ink"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
                          Handoff message
                          <textarea
                            value={cfgHandoff}
                            onChange={(e) => setCfgHandoff(e.target.value)}
                            rows={2}
                            className="rounded-input border border-line bg-canvas px-3.5 py-3 text-[14px] font-normal leading-[1.5] outline-none focus:border-ink"
                          />
                        </label>
                      </div>

                      <div className="mt-6 flex justify-end">
                        <button
                          type="button"
                          onClick={saveConfig}
                          disabled={savingConfig}
                          className="rounded-btn bg-ink px-5 py-3 text-[14px] font-medium text-canvas disabled:opacity-60"
                        >
                          {savingConfig ? "Saving…" : "Save changes"}
                        </button>
                      </div>
                    </div>
                  )}
                </motion.div>
              </AnimatePresence>
            </section>
          </div>
        )}
      </main>

      <AnimatePresence>
        {toast && (
          <motion.div
            initial={{ opacity: 0, y: 16 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 12 }}
            role="status"
            className="fixed bottom-6 left-1/2 z-[80] -translate-x-1/2 rounded-full bg-ink px-5 py-3 text-[13.5px] font-medium text-canvas shadow-[0_16px_40px_rgba(0,0,0,0.25)]"
          >
            {toast}
          </motion.div>
        )}
      </AnimatePresence>

      <LiveCallModal
        open={callOpen}
        onClose={() => {
          setCallOpen(false);
          if (activeId) setTimeout(() => loadData(activeId), 800);
        }}
        businessName={active?.business_name || "Your receptionist"}
        workspace={active?.id}
      />
    </>
  );
}
