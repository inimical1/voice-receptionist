"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { motion, useMotionValue, useTransform, type MotionValue } from "framer-motion";
import { Plus, Search } from "lucide-react";
import { DEMO_BUSINESSES, FILTER_KEYS, type DemoBusiness } from "@/lib/demos";
import MediaCard from "./MediaCard";
import LiveCallModal from "./LiveCallModal";

/** Businesses that have an inline badge in the statement and fall into the dock. */
const MORPH_CONTEXTS = ["dentist", "plumbing", "salon_luxe", "auto"] as const;
type MorphContext = (typeof MORPH_CONTEXTS)[number];
const isMorphContext = (ctx: string): ctx is MorphContext =>
  (MORPH_CONTEXTS as readonly string[]).includes(ctx);

const byContext = (ctx: string) => DEMO_BUSINESSES.find((b) => b.context === ctx) as DemoBusiness;

type Phase = "idle" | "falling" | "settled";
type Ease = "linear" | "in" | "out" | "inout";

/** One keyframe of the fall path, in coordinates relative to the destination slot centre. */
type FallKey = {
  /** Normalised fall progress 0..1 */
  p: number;
  /** Offset from slot centre, px */
  x: number;
  y: number;
  /** Scale relative to the final card size */
  s: number;
  /** Rotation in degrees */
  r: number;
  /** Border radius in element px (visually scaled by `s`) */
  b: number;
  /** Easing used from the previous keyframe to this one */
  ease?: Ease;
};

type FallPath = {
  /** Destination slot box, relative to the section */
  left: number;
  top: number;
  width: number;
  height: number;
  /** Per-card scroll stagger 0..1 */
  delay: number;
  keys: FallKey[];
};

function easeValue(t: number, ease?: Ease) {
  switch (ease) {
    case "in":
      return t * t;
    case "out":
      return 1 - (1 - t) * (1 - t);
    case "inout":
      return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
    default:
      return t;
  }
}

function samplePath(keys: FallKey[], p: number): FallKey {
  if (p <= keys[0].p) return keys[0];
  const last = keys[keys.length - 1];
  if (p >= last.p) return last;
  for (let i = 1; i < keys.length; i++) {
    const a = keys[i - 1];
    const b = keys[i];
    if (p <= b.p) {
      const t = easeValue((p - a.p) / (b.p - a.p), b.ease);
      return {
        p,
        x: a.x + (b.x - a.x) * t,
        y: a.y + (b.y - a.y) * t,
        s: a.s + (b.s - a.s) * t,
        r: a.r + (b.r - a.r) * t,
        b: a.b + (b.b - a.b) * t,
      };
    }
  }
  return last;
}

/**
 * One falling tile, rendered in the unclipped overlay as the page scrolls.
 * Its transform is a pure function of scroll progress along the card's keyframe path.
 */
function FallingCard({
  business,
  path,
  progress,
}: {
  business: DemoBusiness;
  path: FallPath;
  progress: MotionValue<number>;
}) {
  const local = useTransform(progress, (v) => {
    const t = (v - path.delay) / (1 - path.delay);
    return Math.min(1, Math.max(0, t));
  });
  const x = useTransform(local, (v) => samplePath(path.keys, v).x);
  const y = useTransform(local, (v) => samplePath(path.keys, v).y);
  const scale = useTransform(local, (v) => samplePath(path.keys, v).s);
  const rotate = useTransform(local, (v) => samplePath(path.keys, v).r);
  const borderRadius = useTransform(local, (v) => `${samplePath(path.keys, v).b}px`);

  return (
    <motion.div
      className="absolute overflow-hidden"
      style={{
        left: path.left,
        top: path.top,
        width: path.width,
        height: path.height,
        x,
        y,
        scale,
        rotate,
        borderRadius,
        backgroundColor: business.media.accent,
        boxShadow: "0 18px 40px rgba(15, 15, 15, 0.22)",
        willChange: "transform",
      }}
    >
      <MediaCard business={business} variant="bare" />
    </motion.div>
  );
}

/**
 * Scroll-linked showcase — normal page scroll, no sticky pinning.
 *
 * 1. Statement with inline squircle video badges sits in normal flow.
 * 2. Below it the dark dock scrolls in naturally, empty (placeholder slots only).
 * 3. As the dock enters the viewport, each badge detaches from the sentence and is driven
 *    along a scroll-linked keyframe path — a small sideways drift, a tumble, then a growing
 *    fall into its card slot with a tiny landing squash.
 * 4. Scrolling back up reverses the path and restores the badges in the sentence.
 */
export default function Showcase() {
  const router = useRouter();
  const sectionRef = useRef<HTMLElement | null>(null);
  const dockRef = useRef<HTMLDivElement | null>(null);
  const [stickyEnabled, setStickyEnabled] = useState(false);
  const [phase, setPhase] = useState<Phase>("idle");
  const phaseRef = useRef<Phase>("idle");
  const [paths, setPaths] = useState<Record<string, FallPath>>({});
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("All");
  const [activeDemo, setActiveDemo] = useState<DemoBusiness | null>(null);

  const badgeRefs = useRef(new Map<string, HTMLElement>());
  const slotRefs = useRef(new Map<string, HTMLElement>());

  useEffect(() => {
    const mq = window.matchMedia("(min-width: 768px)");
    const update = () =>
      setStickyEnabled(mq.matches && !window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);

  // Scroll-linked progress, driven directly from the dock's rect (not useScroll's target ref,
  // which framer v15 refuses to attach when the ref element only renders after mount).
  // 0 = dock top entering the bottom of the viewport; 1 = dock top at the viewport centre.
  // Remapped so the fall starts as the dock peeks in and completes when the slots are on screen.
  const rawProgress = useMotionValue(0);
  const fallProgress = useTransform(rawProgress, (v) => {
    const t = (v - 0.06) / (0.96 - 0.06);
    return Math.min(1, Math.max(0, t));
  });

  const setPhaseBoth = useCallback((p: Phase) => {
    if (phaseRef.current === p) return;
    phaseRef.current = p;
    setPhase(p);
  }, []);

  const syncPhase = useCallback(
    (p: number) => {
      setPhaseBoth(p <= 0.001 ? "idle" : p >= 0.999 ? "settled" : "falling");
    },
    [setPhaseBoth]
  );

  // Measure every badge and its destination slot (both relative to the section) and build the
  // keyframe path from the badge position to the slot. Differences are scroll-invariant.
  const measure = useCallback(() => {
    const section = sectionRef.current;
    if (!section) return;
    const sr = section.getBoundingClientRect();
    const next: Record<string, FallPath> = {};

    MORPH_CONTEXTS.forEach((ctx, idx) => {
      const badge = badgeRefs.current.get(ctx);
      const slot = slotRefs.current.get(ctx);
      if (!badge || !slot) return;
      const br = badge.getBoundingClientRect();
      const sl = slot.getBoundingClientRect();
      if (br.width === 0 || sl.width === 0) return;

      const width = sl.width;
      const height = sl.height;
      // Centre-to-centre offset from the destination slot to the inline badge.
      const dx = br.left + br.width / 2 - (sl.left + sl.width / 2);
      const dy = br.top + br.height / 2 - (sl.top + sl.height / 2);
      const s0 = br.width / width;
      // Small organic sideways drift + tumble; deterministic per card so re-measures never jump.
      const dir = idx % 2 === 0 ? 1 : -1;
      const rnd = (seed: number) => {
        const x = Math.sin(idx * 12.9898 + seed * 78.233) * 43758.5453;
        return x - Math.floor(x);
      };
      const sway = dir * (18 + idx * 5 + rnd(1) * 12);
      const tilt = dir * (6 + rnd(2) * 5);
      const lift = rnd(3) * 14;

      const keys: FallKey[] = [
        // 0 — sitting in the sentence, matching the inline badge exactly
        { p: 0, x: dx, y: dy, s: s0, r: tilt, b: 13 / s0, ease: "linear" },
        // lift off and drift sideways while barely dropping
        { p: 0.2, x: dx + sway * 0.5, y: dy * 0.9 - lift, s: s0 + (1 - s0) * 0.14, r: tilt * 0.35, b: 56, ease: "inout" },
        // curve out then back in, growing
        { p: 0.5, x: dx * 0.52 + sway * 0.85, y: dy * 0.55, s: s0 + (1 - s0) * 0.44, r: -tilt * 0.8, b: 38, ease: "inout" },
        // gravity takes over — accelerate toward the slot
        { p: 0.8, x: dx * 0.12 - sway * 0.3, y: dy * 0.14, s: 0.87, r: -tilt * 0.2, b: 28, ease: "in" },
        // land with a small squash overshoot
        { p: 0.9, x: 0, y: 10, s: 1.035, r: 0, b: 24, ease: "in" },
        // tiny rebound
        { p: 0.96, x: 0, y: -3, s: 0.995, r: 0, b: 24, ease: "out" },
        // settle in the slot
        { p: 1, x: 0, y: 0, s: 1, r: 0, b: 24, ease: "out" },
      ];

      next[ctx] = {
        left: sl.left - sr.left,
        top: sl.top - sr.top,
        width,
        height,
        delay: idx * 0.05,
        keys,
      };
    });

    setPaths(next);
  }, []);

  // Measure on mount/enable, on filter/search changes (slots move), and on any resize.
  useEffect(() => {
    if (!stickyEnabled) return;
    measure();
    const onResize = () => measure();
    window.addEventListener("resize", onResize);
    const ro = new ResizeObserver(onResize);
    if (sectionRef.current) ro.observe(sectionRef.current);
    return () => {
      window.removeEventListener("resize", onResize);
      ro.disconnect();
    };
  }, [stickyEnabled, filter, query, measure]);

  // Track how far the dock has travelled up the viewport on every scroll frame.
  useEffect(() => {
    if (!stickyEnabled) return;
    let raf = 0;
    const update = () => {
      raf = 0;
      const dock = dockRef.current;
      if (!dock) return;
      const vh = window.innerHeight || 1;
      const top = dock.getBoundingClientRect().top;
      // start: dock top at viewport bottom (progress 0); end: dock top at viewport centre (1).
      const raw = Math.min(1, Math.max(0, (vh - top) / (vh * 0.5)));
      rawProgress.set(raw);
      syncPhase(fallProgress.get());
    };
    const request = () => {
      if (!raf) raf = requestAnimationFrame(update);
    };
    update();
    window.addEventListener("scroll", request, { passive: true });
    window.addEventListener("resize", request);
    // Keep tracking while Lenis is animating scroll position.
    const id = window.setInterval(request, 120);
    return () => {
      if (raf) cancelAnimationFrame(raf);
      window.clearInterval(id);
      window.removeEventListener("scroll", request);
      window.removeEventListener("resize", request);
    };
  }, [stickyEnabled, rawProgress, fallProgress, syncPhase]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return DEMO_BUSINESSES.filter((b) => {
      const matchesFilter = filter === "All" || b.filterKey === filter;
      const matchesQuery =
        !q ||
        [b.name, b.category, b.filterKey, b.tagline, b.context].some((s) => s.toLowerCase().includes(q));
      return matchesFilter && matchesQuery;
    });
  }, [query, filter]);

  const openTalkLive = (b: DemoBusiness) => setActiveDemo(b);
  const useTemplate = (b: DemoBusiness) => router.push(`/build?template=${encodeURIComponent(b.context)}`);

  const statement = (withBadges: boolean) => (
    <div className="mx-auto max-w-[1080px] text-center">
      <p className="display-tight text-[clamp(2.1rem,5.4vw,4.4rem)] leading-[1.06] text-ink">
        Your AI{" "}
        <InlineBadge
          word="Dental"
          context="dentist"
          enabled={withBadges}
          hidden={withBadges && phase !== "idle" && Boolean(paths.dentist)}
          badgeRefs={badgeRefs}
        />{" "}
        receptionist answers every{" "}
        <InlineBadge
          word="Plumbing"
          context="plumbing"
          enabled={withBadges}
          hidden={withBadges && phase !== "idle" && Boolean(paths.plumbing)}
          badgeRefs={badgeRefs}
        />{" "}
        call, books{" "}
        <InlineBadge
          word="Salon"
          context="salon_luxe"
          enabled={withBadges}
          hidden={withBadges && phase !== "idle" && Boolean(paths.salon_luxe)}
          badgeRefs={badgeRefs}
        />{" "}
        clients, and syncs{" "}
        <InlineBadge
          word="Auto"
          context="auto"
          enabled={withBadges}
          hidden={withBadges && phase !== "idle" && Boolean(paths.auto)}
          badgeRefs={badgeRefs}
        />{" "}
        schedules 24/7.
      </p>
    </div>
  );

  const dock = (
    <div className="dark-field w-full overflow-hidden p-4 sm:p-6">
      {/* Dock header bar */}
      <div className="flex flex-col gap-3 border-b border-[#262626] pb-4 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
        <div className="flex items-center gap-2.5">
          <span className="h-2.5 w-2.5 animate-pulse-dot rounded-full bg-grass" aria-hidden="true" />
          <span className="font-mono text-[12px] uppercase tracking-[0.08em] text-[#D6D6D6]">
            Interactive Voice Demos
          </span>
        </div>
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <label className="relative block">
            <span className="sr-only">Search business types</span>
            <Search
              size={15}
              strokeWidth={1.8}
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#8A8A8A]"
              aria-hidden="true"
            />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search business type…"
              className="h-9 w-full rounded-[12px] border border-[#333] bg-graphite pl-9 pr-3 text-[13px] text-canvas outline-none placeholder:text-[#7E7E7E] focus:border-[#6A6A6A] sm:w-[230px]"
            />
          </label>
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter by business type">
            {FILTER_KEYS.map((key) => {
              const selected = filter === key;
              return (
                <button
                  key={key}
                  type="button"
                  aria-pressed={selected}
                  onClick={() => setFilter(key)}
                  className={`rounded-full px-3 py-1.5 text-[12px] font-medium transition-colors ${
                    selected
                      ? "bg-canvas text-ink"
                      : "border border-[#333] bg-graphite text-[#C9C9C9] hover:border-[#555] hover:text-canvas"
                  }`}
                >
                  {key}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {/* Cards */}
      <div className="mt-5">
        {filtered.length === 0 ? (
          <div className="flex h-[260px] flex-col items-center justify-center gap-2 rounded-[24px] border border-dashed border-[#333] text-center">
            <p className="text-[15px] font-medium text-canvas">No demo matches “{query}”.</p>
            <p className="text-[13px] text-[#9A9A9A]">Try “dentist”, “salon”, or clear the filter.</p>
            <button
              type="button"
              onClick={() => {
                setQuery("");
                setFilter("All");
              }}
              className="mt-2 rounded-full bg-canvas px-4 py-2 text-[12.5px] font-medium text-ink"
            >
              Clear search
            </button>
          </div>
        ) : (
          <div className="flex snap-x snap-mandatory gap-3 overflow-x-auto pb-2">
            {filtered.map((b) => {
              const card = (
                <MediaCard
                  business={b}
                  variant="card"
                  onTalkLive={() => openTalkLive(b)}
                  onUseTemplate={() => useTemplate(b)}
                />
              );
              const morph = stickyEnabled && isMorphContext(b.context);
              return (
                <div key={b.context} className="w-[78vw] min-w-[240px] shrink-0 snap-start sm:w-[290px] lg:w-[252px]">
                  {!stickyEnabled ? (
                    // Static / mobile layout: plain cards.
                    <div className="w-full">{card}</div>
                  ) : morph ? (
                    <div
                      ref={(el) => {
                        if (el) slotRefs.current.set(b.context, el);
                        else slotRefs.current.delete(b.context);
                      }}
                      className="relative aspect-square w-full"
                    >
                      {/* Empty slot waiting for the badge to fall in */}
                      <div
                        className="absolute inset-0 rounded-[24px] border border-[#242424] bg-[#161616]"
                        aria-hidden="true"
                      />
                      {phase === "settled" && <div className="absolute inset-0">{card}</div>}
                    </div>
                  ) : phase !== "idle" ? (
                    // No inline badge to fall from (real estate): fades up as the dock arrives.
                    <motion.div
                      initial={{ opacity: 0, y: 24 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{ duration: 0.45, delay: 0.25, ease: [0.22, 1, 0.36, 1] }}
                      className="w-full"
                    >
                      {card}
                    </motion.div>
                  ) : (
                    <div
                      className="aspect-square w-full rounded-[24px] border border-[#242424] bg-[#161616]"
                      aria-hidden="true"
                    />
                  )}
                </div>
              );
            })}

            {/* Custom business card — fully customizable via the builder */}
            <Link
              href="/build"
              className="group flex aspect-square w-[78vw] min-w-[240px] shrink-0 snap-start flex-col items-center justify-center gap-4 rounded-[24px] border border-dashed border-[#3A3A3A] bg-graphite p-6 text-center transition-colors hover:border-[#6A6A6A] hover:bg-[#232323] sm:w-[290px] lg:w-[252px]"
            >
              <span className="flex h-16 w-16 items-center justify-center rounded-full border border-[#3A3A3A] bg-[#0F0F0F] text-canvas transition-transform group-hover:scale-105">
                <Plus size={28} strokeWidth={1.8} />
              </span>
              <span className="font-display text-[19px] font-medium tracking-[-0.02em] text-white">
                Customize yours
              </span>
              <span className="max-w-[22ch] text-[12.5px] leading-[1.4] text-[#9A9A9A]">
                Start from scratch with your own business, services and voice.
              </span>
            </Link>
          </div>
        )}
      </div>
    </div>
  );

  // Mobile / reduced-motion: static two sections, no morphing.
  if (!stickyEnabled) {
    return (
      <>
        <section id="demos" className="scroll-mt-24 px-4 py-16 sm:py-20">
          <div className="mx-auto w-full max-w-[1180px]">{statement(false)}</div>
        </section>
        <section className="px-4 pb-16 sm:pb-20">
          <div className="mx-auto w-full max-w-[1180px]">{dock}</div>
        </section>
        <LiveCallModal
          open={!!activeDemo}
          onClose={() => setActiveDemo(null)}
          businessName={activeDemo?.name || ""}
          context={activeDemo?.context}
          customizeHref={activeDemo ? `/build?template=${encodeURIComponent(activeDemo.context)}` : undefined}
        />
      </>
    );
  }

  return (
    <>
      <section id="demos" ref={sectionRef} className="relative scroll-mt-24">
        {/* Statement block: normal flow, scrolls away like any other section. */}
        <div className="flex min-h-[72vh] items-center justify-center px-4 pb-10 pt-28">
          <div className="w-full max-w-[1180px]">{statement(true)}</div>
        </div>

        {/* Dark dock: normal flow below the statement, empty until reached, then badges fall in. */}
        <div ref={dockRef} className="px-4 pb-16 sm:pb-20">
          <div className="mx-auto w-full max-w-[1180px]">{dock}</div>
        </div>

        {/* Unclipped overlay: cards fall from the sentence across the section into their slots. */}
        {phase === "falling" && (
          <div className="pointer-events-none absolute inset-0 z-30" aria-hidden="true">
            {MORPH_CONTEXTS.map((ctx) => {
              const path = paths[ctx];
              if (!path) return null;
              return (
                <FallingCard key={ctx} business={byContext(ctx)} path={path} progress={fallProgress} />
              );
            })}
          </div>
        )}
      </section>

      <LiveCallModal
        open={!!activeDemo}
        onClose={() => setActiveDemo(null)}
        businessName={activeDemo?.name || ""}
        context={activeDemo?.context}
        customizeHref={activeDemo ? `/build?template=${encodeURIComponent(activeDemo.context)}` : undefined}
      />
    </>
  );
}

/**
 * Inline squircle badge in the sentence. Registers its element so the fall animation can
 * measure where in the sentence it sits; when hidden it keeps its space (visibility), so
 * the sentence never reflows as the badge leaves.
 */
function InlineBadge({
  word,
  context,
  enabled,
  hidden,
  badgeRefs,
}: {
  word: string;
  context: string;
  enabled: boolean;
  hidden: boolean;
  badgeRefs: React.RefObject<Map<string, HTMLElement>>;
}) {
  const b = byContext(context);
  return (
    <span
      ref={(el) => {
        if (!enabled) return;
        if (el) badgeRefs.current.set(context, el);
        else badgeRefs.current.delete(context);
      }}
      className={`mx-[0.16em] inline-flex items-center align-middle ${hidden ? "invisible" : ""}`}
      aria-hidden={hidden || undefined}
    >
      <MediaCard business={b} variant="badge" />
      <span className="sr-only">{word}</span>
    </span>
  );
}
