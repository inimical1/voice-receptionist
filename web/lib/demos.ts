import { MEDIA_SLOTS, type MediaSlot } from "./mediaConfig";

export type DemoBusiness = {
  /** Matches backend business context id in config/businesses/*.yaml */
  context: string;
  /** Display name (kept in sync with /api/contexts when available) */
  name: string;
  category: string;
  filterKey: string;
  tagline: string;
  /** Short word shown inside the Stage 1 inline squircle badge */
  badgeWord: string;
  badgeIcon: "dental" | "plumbing" | "salon" | "auto" | "realestate";
  media: MediaSlot;
};

export const DEMO_BUSINESSES: DemoBusiness[] = [
  {
    context: "dentist",
    name: "BrightSmile Dental",
    category: "Dental Clinic",
    filterKey: "Dentist",
    tagline: "Books checkups, cleanings & fillings",
    badgeWord: "Dental",
    badgeIcon: "dental",
    media: MEDIA_SLOTS.dentist,
  },
  {
    context: "plumbing",
    name: "RapidFlow Plumbing",
    category: "Plumbing Service",
    filterKey: "Plumber",
    tagline: "Schedules leak repairs & emergencies",
    badgeWord: "Plumbing",
    badgeIcon: "plumbing",
    media: MEDIA_SLOTS.plumbing,
  },
  {
    context: "salon_luxe",
    name: "Luxe Hair Salon",
    category: "Hair Salon",
    filterKey: "Salon",
    tagline: "Takes haircut, colour & facial bookings",
    badgeWord: "Salon",
    badgeIcon: "salon",
    media: MEDIA_SLOTS.salon,
  },
  {
    context: "auto",
    name: "TorqueWorks Auto",
    category: "Auto Mechanic",
    filterKey: "Mechanic",
    tagline: "Reserves service bays & inspections",
    badgeWord: "Auto",
    badgeIcon: "auto",
    media: MEDIA_SLOTS.auto,
  },
  {
    context: "realestate",
    name: "Hearthstone Realty",
    category: "Real Estate",
    filterKey: "Real Estate",
    tagline: "Qualifies leads & books viewings",
    badgeWord: "Real Estate",
    badgeIcon: "realestate",
    media: MEDIA_SLOTS.realestate,
  },
];

export const FILTER_KEYS = ["All", "Dentist", "Plumber", "Salon", "Mechanic", "Real Estate"];
