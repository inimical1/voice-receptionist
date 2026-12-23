"use client";

import { useState } from "react";
import Link from "next/link";
import { ArrowRight, Clock3, PhoneCall, SlidersHorizontal, Sparkles } from "lucide-react";
import Nav from "@/components/Nav";
import Showcase from "@/components/Showcase";
import LiveCallModal from "@/components/LiveCallModal";
import { DEMO_BUSINESSES } from "@/lib/demos";

export default function HomePage() {
  const [demoOpen, setDemoOpen] = useState(false);
  const featured = DEMO_BUSINESSES[0];

  return (
    <>
      <Nav />

      <main>
        {/* Hero */}
        <section className="relative overflow-hidden px-4 pb-16 pt-32 sm:pt-40">
          <div className="mx-auto w-full max-w-[1180px]">
            <div className="grid items-end gap-10 lg:grid-cols-[1.35fr_1fr]">
              <div>
                <h1 className="display-tight max-w-[13ch] text-[clamp(3.2rem,9vw,5.5rem)] text-ink">
                  Never miss another customer call.
                </h1>
                <p className="mt-7 max-w-[52ch] text-[17px] leading-[1.5] text-muted">
                  Any local business can deploy a custom AI voice receptionist in minutes. It answers in
                  your brand&rsquo;s voice, books appointments straight into your calendar, and never puts a
                  caller on hold.
                </p>
                <div className="mt-9 flex flex-wrap items-center gap-3">
                  <button
                    type="button"
                    onClick={() => setDemoOpen(true)}
                    className="inline-flex items-center gap-2 rounded-btn bg-ink px-6 py-3.5 text-[15px] font-medium text-canvas transition-transform hover:-translate-y-px active:translate-y-0"
                  >
                    <PhoneCall size={17} strokeWidth={1.9} />
                    Try Live Call Demo
                  </button>
                  <Link
                    href="/build"
                    className="inline-flex items-center gap-2 rounded-btn border border-line bg-white px-6 py-3.5 text-[15px] font-medium text-ink transition-colors hover:bg-surface"
                  >
                    Create Your Receptionist
                    <ArrowRight size={16} strokeWidth={1.9} />
                  </Link>
                </div>
              </div>

              <div className="relative hidden lg:block">
                <div className="panel overflow-hidden p-3">
                  <div className="overflow-hidden rounded-[24px] bg-[#EDEDED]">
                    <video
                      className="aspect-[4/3] w-full object-cover"
                      src="/media/reception-bell.mp4"
                      autoPlay
                      muted
                      loop
                      playsInline
                      preload="metadata"
                      aria-label="AI receptionist demo preview"
                    />
                  </div>
                  <div className="flex items-center justify-between px-3 pb-1 pt-4">
                    <div>
                      <div className="font-display text-[17px] font-medium tracking-[-0.02em]">Reception, answered</div>
                      <div className="text-[12.5px] text-muted">Picks up every call, books appointments</div>
                    </div>
                    <span className="rounded-full bg-[#E7F4DF] px-3 py-1 font-mono text-[11px] font-medium uppercase tracking-[0.04em] text-[#2E5A1D]">
                      Live 24/7
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Two-stage scroll-linked industry showcase */}
        <Showcase />

        {/* How it works / feature bento */}
        <section id="how-it-works" className="scroll-mt-24 px-4 py-16 sm:py-24">
          <div className="mx-auto w-full max-w-[1180px]">
            <div className="max-w-[720px]">
              <h2 className="display-tight text-[clamp(2.1rem,4.6vw,3.5rem)] text-ink">
                From phone number to booked appointment in three steps.
              </h2>
            </div>

            <div className="mt-12 grid gap-4 md:grid-cols-3">
              <article className="panel flex flex-col gap-5 bg-surface p-7">
                <span className="flex h-11 w-11 items-center justify-center rounded-[14px] bg-ink text-canvas">
                  <Sparkles size={20} strokeWidth={1.8} />
                </span>
                <div>
                  <h3 className="font-display text-[23px] font-medium tracking-[-0.03em] text-ink">
                    Pick or search your industry
                  </h3>
                  <p className="mt-2 text-[14.5px] leading-[1.5] text-muted">
                    Start from a dental, plumbing, salon, auto or real-estate template. Everything is
                    editable, and your receptionist speaks in your brand&rsquo;s tone.
                  </p>
                </div>
                <div className="mt-auto flex flex-wrap gap-1.5">
                  {["Dentist", "Plumber", "Salon", "Mechanic"].map((t) => (
                    <span key={t} className="rounded-full border border-line bg-canvas px-3 py-1 text-[12px] text-muted">
                      {t}
                    </span>
                  ))}
                </div>
              </article>

              <article className="panel flex flex-col gap-5 p-7">
                <span className="flex h-11 w-11 items-center justify-center rounded-[14px] bg-surface text-ink">
                  <SlidersHorizontal size={20} strokeWidth={1.8} />
                </span>
                <div>
                  <h3 className="font-display text-[23px] font-medium tracking-[-0.03em] text-ink">
                    Add your hours, services &amp; voice
                  </h3>
                  <p className="mt-2 text-[14.5px] leading-[1.5] text-muted">
                    Set opening hours, service durations and prices, FAQs, and the voice that answers.
                    No code, no phone-tree menus.
                  </p>
                </div>
                <div className="mt-auto rounded-[16px] border border-line bg-canvas p-4 font-mono text-[12px] text-muted">
                  <div className="flex justify-between">
                    <span>Dental checkup</span>
                    <span>30 min · ₹500</span>
                  </div>
                  <div className="mt-1.5 flex justify-between">
                    <span>Teeth cleaning</span>
                    <span>45 min · ₹1500</span>
                  </div>
                </div>
              </article>

              <article className="panel flex flex-col gap-5 bg-ink p-7 text-canvas">
                <span className="flex h-11 w-11 items-center justify-center rounded-[14px] bg-canvas text-ink">
                  <Clock3 size={20} strokeWidth={1.8} />
                </span>
                <div>
                  <h3 className="font-display text-[23px] font-medium tracking-[-0.03em] text-white">
                    Go live with instant booking
                  </h3>
                  <p className="mt-2 text-[14.5px] leading-[1.5] text-[#B9B9B9]">
                    Share your live link or number. Every call is transcribed, every booking lands in
                    your dashboard with double-booking protection built in.
                  </p>
                </div>
                <div className="mt-auto flex items-center gap-2 font-mono text-[12px] text-[#B9B9B9]">
                  <span className="h-2 w-2 animate-pulse-dot rounded-full bg-grass" aria-hidden="true" />
                  Receptionist online
                </div>
              </article>
            </div>
          </div>
        </section>

        {/* Closing CTA */}
        <section className="px-4 pb-20">
          <div className="mx-auto w-full max-w-[1180px]">
            <div className="dark-field flex flex-col items-start justify-between gap-8 px-7 py-12 sm:px-12 md:flex-row md:items-center">
              <div>
                <h2 className="display-tight max-w-[16ch] text-[clamp(2rem,4.4vw,3.4rem)] text-white">
                  Build your receptionist today.
                </h2>
                <p className="mt-4 max-w-[46ch] text-[15px] leading-[1.5] text-[#B9B9B9]">
                  Start free in the builder. Create an account only when you&rsquo;re ready to save and go
                  live.
                </p>
              </div>
              <div className="flex flex-wrap gap-3">
                <Link
                  href="/build"
                  className="inline-flex items-center gap-2 rounded-btn bg-canvas px-6 py-3.5 text-[15px] font-medium text-ink transition-transform hover:-translate-y-px"
                >
                  Build yours
                  <ArrowRight size={16} strokeWidth={1.9} />
                </Link>
                <button
                  type="button"
                  onClick={() => setDemoOpen(true)}
                  className="inline-flex items-center gap-2 rounded-btn border border-[#3A3A3A] px-6 py-3.5 text-[15px] font-medium text-canvas transition-colors hover:bg-graphite"
                >
                  Talk to a demo
                </button>
              </div>
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-line px-4 py-10">
        <div className="mx-auto flex w-full max-w-[1180px] flex-col gap-6 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-2.5">
            <span className="flex h-7 w-7 items-center justify-center rounded-[9px] bg-ink text-[13px] font-semibold text-canvas">
              S
            </span>
            <span className="font-display text-[16px] font-medium tracking-[-0.02em]">Samantha</span>
          </div>
          <nav aria-label="Footer" className="flex flex-wrap gap-x-6 gap-y-2 text-[13.5px] text-muted">
            <Link href="/#demos" className="hover:text-ink">Demos</Link>
            <Link href="/#how-it-works" className="hover:text-ink">How It Works</Link>
            <Link href="/build" className="hover:text-ink">Templates</Link>
            <Link href="/admin" className="hover:text-ink">Dashboard</Link>
            <Link href="/auth" className="hover:text-ink">Sign In</Link>
          </nav>
          <p className="font-mono text-[11.5px] text-[#6B6B6B]">© 2026 Samantha</p>
        </div>
      </footer>

      <LiveCallModal
        open={demoOpen}
        onClose={() => setDemoOpen(false)}
        businessName={featured.name}
        context={featured.context}
        customizeHref={`/build?template=${encodeURIComponent(featured.context)}`}
      />
    </>
  );
}
