"use client";

type WaveformProps = {
  /** 0..1 microphone input level */
  userLevel: number;
  /** 0..1 agent audio level */
  agentLevel: number;
  /** Which side is currently active, if any */
  active: "agent" | "user" | null;
  bars?: number;
  className?: string;
};

/**
 * Minimal audio waveform: sky (#4DC5E5) when the AI speaks, sun (#E9D352) when the caller speaks.
 */
export default function Waveform({ userLevel, agentLevel, active, bars = 32, className = "" }: WaveformProps) {
  const color = active === "agent" ? "#4DC5E5" : active === "user" ? "#E9D352" : "#3C3C3C";
  const level = active === "agent" ? Math.max(0.25, agentLevel) : active === "user" ? Math.max(0.25, userLevel) : 0.12;

  return (
    <div
      className={`flex h-14 items-center justify-center gap-[3px] ${className}`}
      role="img"
      aria-label={active === "agent" ? "AI receptionist speaking" : active === "user" ? "You are speaking" : "Audio waveform idle"}
    >
      {Array.from({ length: bars }).map((_, i) => {
        const center = 1 - Math.abs(i - (bars - 1) / 2) / ((bars - 1) / 2);
        const base = 0.22 + center * 0.55;
        const height = Math.max(8, Math.round(base * level * 56 + 6));
        return (
          <span
            key={i}
            className="w-[3px] rounded-full transition-[height,background-color] duration-150"
            style={{
              height: `${height}px`,
              backgroundColor: color,
              opacity: active ? 0.55 + center * 0.45 : 0.35,
            }}
          />
        );
      })}
    </div>
  );
}
