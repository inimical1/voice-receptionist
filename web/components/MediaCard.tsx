"use client";

import { useEffect, useState } from "react";
import { Building2, Car, Scissors, Smile, Wrench } from "lucide-react";
import { PLACEHOLDER_LABEL } from "@/lib/mediaConfig";
import type { DemoBusiness } from "@/lib/demos";

const ICONS = {
  dental: Smile,
  plumbing: Wrench,
  salon: Scissors,
  auto: Car,
  realestate: Building2,
} as const;

type MediaCardProps = {
  business: DemoBusiness;
  /**
   * "badge": small inline squircle inside the statement.
   * "card": full dock tile.
   * "bare": just the video/image tile content (no overlay UI) — used while falling.
   */
  variant: "badge" | "card" | "bare";
  onTalkLive?: () => void;
  onUseTemplate?: () => void;
  /** Badge variant only: rendered square size in px (defaults to 46). */
  sizePx?: number;
};

/**
 * Renders either the inline squircle badge (small, with the same video) or the full dock card.
 * Video slots autoplay muted on loop; empty slots render an accent placeholder.
 */
export default function MediaCard({ business, variant, onTalkLive, onUseTemplate, sizePx = 46 }: MediaCardProps) {
  const Icon = ICONS[business.badgeIcon];
  const { media } = business;
  const [isDev, setIsDev] = useState(false);

  useEffect(() => {
    setIsDev(process.env.NODE_ENV !== "production");
  }, []);

  const hasVideo = !!media.src && (media.kind ?? "video") === "video";
  const hasImage = !!media.src && media.kind === "image";

  if (variant === "bare") {
    return (
      <>
        {hasVideo && (
          <video
            className="h-full w-full object-cover"
            src={media.src}
            poster={media.poster}
            autoPlay
            muted
            loop
            playsInline
            preload="metadata"
          />
        )}
        {hasImage && (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={media.src} alt="" className="h-full w-full object-cover" />
        )}
        {!hasVideo && !hasImage && (
          <span className="flex h-full w-full items-center justify-center">
            <Icon size={30} strokeWidth={1.8} color="#0F0F0F" />
          </span>
        )}
      </>
    );
  }

  if (variant === "badge") {
    return (
      <span
        className="squircle-badge relative inline-flex overflow-hidden"
        style={{
          backgroundColor: media.accent,
          width: sizePx,
          height: sizePx,
          borderRadius: Math.round(sizePx * 0.28),
        }}
        aria-hidden="true"
      >
        {hasVideo && (
          <video
            className="h-full w-full object-cover"
            src={media.src}
            autoPlay
            muted
            loop
            playsInline
            preload="metadata"
          />
        )}
        {hasImage && (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={media.src} alt="" className="h-full w-full object-cover" />
        )}
        {!hasVideo && !hasImage && <Icon size={Math.round(sizePx * 0.42)} strokeWidth={1.9} color="#0F0F0F" />}
        <span
          className="pointer-events-none absolute inset-0"
          style={{
            borderRadius: Math.round(sizePx * 0.28),
            background:
              "linear-gradient(160deg, rgba(255,255,255,0.5) 0%, rgba(255,255,255,0.06) 38%, rgba(0,0,0,0.14) 100%)",
          }}
        />
      </span>
    );
  }

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={onTalkLive}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onTalkLive?.();
        }
      }}
      className="group relative aspect-square w-full cursor-pointer overflow-hidden rounded-[24px] outline-none transition-transform duration-200 hover:-translate-y-1 focus-visible:ring-2 focus-visible:ring-white"
      style={{ backgroundColor: hasVideo || hasImage ? "#1E1E1E" : media.accent }}
      aria-label={`Talk live with ${business.name}`}
    >
      {hasVideo && (
        <video
          className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-[1.03]"
          src={media.src}
          poster={media.poster}
          autoPlay
          muted
          loop
          playsInline
          preload="metadata"
        />
      )}
      {hasImage && (
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={media.src}
          alt=""
          className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-[1.03]"
        />
      )}
      {!hasVideo && !hasImage && (
        <div className="absolute inset-0 flex flex-col items-center justify-start gap-3 p-6 pb-32 pt-10 text-center">
          <div
            className="pointer-events-none absolute inset-0 opacity-25"
            style={{
              backgroundImage: "radial-gradient(circle at 1px 1px, rgba(15,15,15,0.55) 1.2px, transparent 1.2px)",
              backgroundSize: "10px 10px",
            }}
            aria-hidden="true"
          />
          <span
            className="relative flex h-16 w-16 items-center justify-center rounded-[18px] bg-[#0F0F0F] text-white shadow-[inset_0_2px_3px_rgba(255,255,255,0.25),inset_0_-6px_12px_rgba(0,0,0,0.4)]"
            aria-hidden="true"
          >
            <Icon size={30} strokeWidth={1.8} />
          </span>
          {isDev && (
            <span className="relative rounded-full bg-[#0F0F0F]/85 px-3 py-1 font-mono text-[10px] uppercase tracking-[0.04em] text-white">
              {PLACEHOLDER_LABEL}
            </span>
          )}
        </div>
      )}

      <div className="absolute inset-x-0 bottom-0 flex flex-col gap-3 bg-gradient-to-t from-black/95 via-black/70 to-transparent p-4 pt-20">
        <div className="flex items-end justify-between gap-3">
          <div>
            <div className="font-display text-[20px] font-medium leading-tight tracking-[-0.03em] text-white">
              {business.name}
            </div>
            <div className="text-[12.5px] text-white/75">{business.tagline}</div>
          </div>
          <span className="shrink-0 rounded-full border border-white/25 px-2.5 py-1 font-mono text-[10px] uppercase tracking-[0.04em] text-white/85">
            {business.filterKey}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onTalkLive?.();
            }}
            className="flex-1 whitespace-nowrap rounded-full bg-canvas px-3 py-2.5 text-[12.5px] font-medium text-ink transition-transform hover:-translate-y-px active:translate-y-0"
          >
            Talk Live
          </button>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onUseTemplate?.();
            }}
            className="flex-1 whitespace-nowrap rounded-full bg-white/15 px-3 py-2.5 text-[12.5px] font-medium text-white backdrop-blur-sm transition-colors hover:bg-white/25"
          >
            Use Template
          </button>
        </div>
      </div>
    </div>
  );
}
