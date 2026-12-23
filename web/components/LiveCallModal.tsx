"use client";

import { useEffect } from "react";
import Link from "next/link";
import { AnimatePresence, motion } from "framer-motion";
import { CalendarCheck, Mic, MicOff, PhoneOff, X } from "lucide-react";
import { useVoiceCall, type CallState } from "@/lib/useVoiceCall";
import Waveform from "./Waveform";

const STATE_LABEL: Record<CallState, string> = {
  idle: "Ready to connect",
  connecting: "Connecting…",
  listening: "Listening",
  user_speaking: "You're speaking",
  thinking: "Thinking…",
  agent_speaking: "Receptionist speaking",
};

type LiveCallModalProps = {
  open: boolean;
  onClose: () => void;
  businessName: string;
  /** Demo context id (config/businesses/<context>.yaml) */
  context?: string;
  /** Saved workspace id (preferred over context when set) */
  workspace?: string;
  /** Pre-fills the "Save & Customize" link */
  customizeHref?: string;
};

export default function LiveCallModal({
  open,
  onClose,
  businessName,
  context,
  workspace,
  customizeHref,
}: LiveCallModalProps) {
  const call = useVoiceCall({ context, workspace });
  const { state, start, end, muted, setMuted, userLevel, agentLevel, transcript, bookings, tools, error, handoff, elapsed, lastTiming } =
    call;

  // Auto-start the call when the modal opens; tear down on close.
  useEffect(() => {
    if (open) {
      const t = setTimeout(() => {
        start();
      }, 180);
      return () => clearTimeout(t);
    }
    end();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // Close on Escape
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const activeSide: "agent" | "user" | null =
    state === "agent_speaking" ? "agent" : state === "user_speaking" ? "user" : null;
  const mm = String(Math.floor(elapsed / 60)).padStart(2, "0");
  const ss = String(elapsed % 60).padStart(2, "0");
  const live = state !== "idle" && state !== "connecting";
  const href = customizeHref || (context ? `/build?template=${encodeURIComponent(context)}` : "/build");

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="fixed inset-0 z-[60] flex items-end justify-center bg-[rgba(15,15,15,0.45)] p-3 backdrop-blur-sm sm:items-center sm:p-6"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.2 }}
          onClick={(e) => {
            if (e.target === e.currentTarget) onClose();
          }}
          role="dialog"
          aria-modal="true"
          aria-label={`Live voice call with ${businessName}`}
        >
          <motion.div
            className="flex max-h-[92vh] w-full max-w-[980px] flex-col overflow-hidden rounded-[32px] border border-[#2A2A2A] bg-ink text-canvas shadow-[0_40px_90px_rgba(0,0,0,0.45)]"
            initial={{ y: 36, opacity: 0, scale: 0.985 }}
            animate={{ y: 0, opacity: 1, scale: 1 }}
            exit={{ y: 24, opacity: 0, scale: 0.985 }}
            transition={{ type: "spring", stiffness: 380, damping: 34 }}
          >
            {/* Header */}
            <div className="flex items-center justify-between gap-4 border-b border-[#262626] px-5 py-4 sm:px-7">
              <div className="min-w-0">
                <div className="flex items-center gap-2.5">
                  <span
                    className={`h-2.5 w-2.5 rounded-full ${
                      live ? "animate-pulse-dot bg-grass" : state === "connecting" ? "bg-sun" : "bg-[#555]"
                    }`}
                    aria-hidden="true"
                  />
                  <span className="truncate font-display text-[20px] font-medium tracking-[-0.03em] sm:text-[22px]">
                    {businessName}
                  </span>
                </div>
                <div className="mt-1 flex items-center gap-3 font-mono text-[12px] text-[#A8A8A8]">
                  <span>{STATE_LABEL[state]}</span>
                  <span aria-hidden="true">·</span>
                  <span>
                    {mm}:{ss}
                  </span>
                  {lastTiming && (
                    <>
                      <span aria-hidden="true" className="hidden sm:inline">
                        ·
                      </span>
                      <span className="hidden sm:inline">{Math.round(lastTiming.response_ms)} ms turn</span>
                    </>
                  )}
                </div>
              </div>
              <button
                type="button"
                onClick={onClose}
                aria-label="Close call window"
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full border border-[#333] bg-graphite text-canvas transition-colors hover:bg-[#2A2A2A]"
              >
                <X size={18} strokeWidth={1.8} />
              </button>
            </div>

            {/* Body: waveform + transcript */}
            <div className="grid min-h-0 flex-1 grid-cols-1 md:grid-cols-[1fr_1.05fr]">
              {/* Left: waveform + status + booked card */}
              <div className="flex flex-col justify-between gap-5 border-b border-[#262626] p-5 sm:p-7 md:border-b-0 md:border-r">
                <div>
                  <div className="rounded-[24px] border border-[#2A2A2A] bg-graphite px-4 py-5">
                    <Waveform userLevel={userLevel} agentLevel={agentLevel} active={activeSide} />
                    <div className="mt-3 flex items-center justify-center gap-5 font-mono text-[11px] uppercase tracking-[0.05em] text-[#9C9C9C]">
                      <span className="flex items-center gap-1.5">
                        <span className="h-2 w-2 rounded-full bg-sky" aria-hidden="true" /> AI speaking
                      </span>
                      <span className="flex items-center gap-1.5">
                        <span className="h-2 w-2 rounded-full bg-sun" aria-hidden="true" /> You
                      </span>
                    </div>
                  </div>

                  {error && (
                    <div role="alert" className="mt-4 rounded-[16px] border border-[#5A2626] bg-[#2A1515] px-4 py-3 text-[13px] text-[#FFB4B4]">
                      {error}
                    </div>
                  )}
                  {handoff && (
                    <div role="status" className="mt-4 rounded-[16px] border border-[#4A4320] bg-[#221F12] px-4 py-3 text-[13px] text-[#F3E7A8]">
                      <div className="font-medium">Connecting you to the team</div>
                      {handoff.reason && <div className="mt-0.5 text-[12px] opacity-80">Reason: {handoff.reason}</div>}
                      {handoff.message && <div className="mt-1 text-[12.5px]">{handoff.message}</div>}
                      {handoff.transfer_extension && (
                        <div className="mt-1 font-mono text-[11px] opacity-80">
                          Transfer extension: {handoff.transfer_extension}
                        </div>
                      )}
                    </div>
                  )}
                </div>

                <div className="space-y-3">
                  {bookings.map((b, i) => (
                    <motion.div
                      key={`${b.id || "b"}-${i}`}
                      initial={{ opacity: 0, y: 10 }}
                      animate={{ opacity: 1, y: 0 }}
                      className="rounded-[20px] border border-[#2F4A26] bg-[#16210F] p-4"
                    >
                      <div className="flex items-center justify-between gap-3">
                        <span className="flex items-center gap-2 text-[13.5px] font-medium text-[#C9EFA8]">
                          <CalendarCheck size={16} strokeWidth={1.9} /> Appointment booked
                        </span>
                        <span className="rounded-full bg-grass px-2.5 py-0.5 font-mono text-[10.5px] font-medium uppercase tracking-[0.04em] text-[#0F0F0F]">
                          Confirmed
                        </span>
                      </div>
                      <div className="mt-2 font-display text-[19px] font-medium tracking-[-0.02em] text-white">
                        {b.service}
                      </div>
                      {b.start && <div className="mt-0.5 font-mono text-[12.5px] text-[#B8D8A4]">{b.start}</div>}
                      {b.id && <div className="mt-1 font-mono text-[11px] text-[#8FB27C]">Booking {b.id}</div>}
                    </motion.div>
                  ))}

                  {tools.length > 0 && !bookings.length && (
                    <div className="rounded-[16px] border border-[#2A2A2A] bg-graphite px-4 py-2.5 font-mono text-[11.5px] text-[#A8A8A8]">
                      {tools[tools.length - 1].summary}
                    </div>
                  )}

                  <Link
                    href={href}
                    className="flex items-center justify-between gap-3 rounded-[16px] bg-canvas px-4 py-3 text-[13.5px] font-medium text-ink transition-transform hover:-translate-y-px"
                  >
                    Want this for your business? Save &amp; Customize
                    <span aria-hidden="true">→</span>
                  </Link>
                </div>
              </div>

              {/* Right: transcript */}
              <div className="flex min-h-[240px] flex-col p-5 sm:p-7">
                <div className="mb-3 flex items-center justify-between">
                  <h3 className="text-[13px] font-medium text-[#CFCFCF]">Live transcript</h3>
                  <span className="font-mono text-[11px] uppercase tracking-[0.05em] text-[#7A7A7A]">
                    WebSocket · 16 kHz PCM
                  </span>
                </div>
                <div className="min-h-0 flex-1 space-y-3 overflow-y-auto pr-1">
                  {transcript.length === 0 && (
                    <p className="rounded-[16px] border border-dashed border-[#333] px-4 py-6 text-center text-[13px] text-[#8C8C8C]">
                      {state === "connecting"
                        ? "Opening the line…"
                        : "Say something like “I'd like to book an appointment this week.”"}
                    </p>
                  )}
                  {transcript.map((line) => (
                    <div
                      key={line.id}
                      className={`flex ${line.role === "user" ? "justify-end" : "justify-start"}`}
                    >
                      <div
                        className={`max-w-[86%] rounded-[16px] px-3.5 py-2.5 font-mono text-[12.5px] leading-relaxed ${
                          line.role === "user"
                            ? "bg-[#3A3412] text-[#F6EBA8]"
                            : "bg-graphite text-[#E8E8E8]"
                        }`}
                      >
                        {line.text}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            {/* Controls */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[#262626] px-5 py-4 sm:px-7">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setMuted(!muted)}
                  aria-pressed={muted}
                  disabled={!live}
                  className="flex items-center gap-2 rounded-full border border-[#333] bg-graphite px-4 py-2.5 text-[13px] font-medium text-canvas transition-colors hover:bg-[#2A2A2A] disabled:opacity-40"
                >
                  {muted ? <MicOff size={16} strokeWidth={1.9} /> : <Mic size={16} strokeWidth={1.9} />}
                  {muted ? "Unmute" : "Mute Mic"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    end();
                    onClose();
                  }}
                  className="flex items-center gap-2 rounded-full bg-alert px-4 py-2.5 text-[13px] font-medium text-white transition-transform hover:-translate-y-px"
                >
                  <PhoneOff size={16} strokeWidth={1.9} />
                  End Call
                </button>
              </div>
              {!live && state === "idle" && (
                <button
                  type="button"
                  onClick={start}
                  className="rounded-full bg-canvas px-5 py-2.5 text-[13px] font-medium text-ink transition-transform hover:-translate-y-px"
                >
                  Start call again
                </button>
              )}
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
