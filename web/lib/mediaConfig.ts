/**
 * MEDIA SLOTS — single source of truth for the interactive showcase dock.
 *
 * HOW TO ADD / SWAP MEDIA (one line per business):
 *   1. Drop your `.mp4` (or animated `.webp` / `.gif` pixel loop) in `web/public/media/`.
 *   2. Set `src` on the matching entry below, e.g.:
 *        plumbing: { src: "/media/plumbing-loop.mp4", accent: "#4DC5E5" }
 *   3. For an animated image instead of video, set `kind: "image"`.
 *
 * When `src` is omitted, the card renders a clean colored placeholder slot with
 * a `[Placeholder: Add .mp4 / pixel loop]` label so media can be dropped in later
 * without touching any component logic.
 *
 * Currently wired:
 *   - dentist: `public/media/dentist-business.mp4` (copied from `dentist business.mp4`)
 *   - plumbing: `public/media/plumbing-leak.mp4` (copied from `plumbing-leak.mp4`)
 *   - salon: `public/media/hair-salon-glass.mp4` (copied from `hair-salon-glass.mp4`)
 *   - auto: `public/media/mechanic-shop.mp4` (copied from `mechanic-shop.mp4`)
 *   - realestate: `public/media/real-estate-home.mp4` (copied from `real-estate-home.mp4`)
 *   - hero preview (not a dock slot): `public/media/reception-bell.mp4`
 */
export type MediaSlot = {
  /** Path under `web/public`, e.g. "/media/dentist-business.mp4". Omit to show placeholder. */
  src?: string;
  /** "video" (default) or "image" for gif/pixel loops. */
  kind?: "video" | "image";
  /** Placeholder / badge accent color. */
  accent: string;
  /** Optional poster image for the video. */
  poster?: string;
};

export const MEDIA_SLOTS: Record<string, MediaSlot> = {
  dentist: {
    src: "/media/dentist-business.mp4",
    kind: "video",
    accent: "#E9D352",
  },
  plumbing: {
    src: "/media/plumbing-leak.mp4",
    kind: "video",
    accent: "#4DC5E5",
  },
  salon: {
    src: "/media/hair-salon-glass.mp4",
    kind: "video",
    accent: "#F9ABFF",
  },
  auto: {
    src: "/media/mechanic-shop.mp4",
    kind: "video",
    accent: "#63AD45",
  },
  realestate: {
    src: "/media/real-estate-home.mp4",
    kind: "video",
    accent: "#4DC5E5",
  },
};

export const PLACEHOLDER_LABEL = "[Placeholder: Add .mp4 / pixel loop]";
