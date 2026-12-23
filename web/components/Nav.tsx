"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { Menu, X } from "lucide-react";
import { api, type AuthUser } from "@/lib/api";

const LINKS = [
  { href: "/#demos", label: "Demos" },
  { href: "/#how-it-works", label: "How It Works" },
  { href: "/build", label: "Templates" },
  { href: "/admin", label: "Admin" },
];

export default function Nav() {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [open, setOpen] = useState(false);
  const pathname = usePathname();

  useEffect(() => {
    let alive = true;
    api
      .me()
      .then((r) => {
        if (alive) setUser(r.authenticated ? r.user : null);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [pathname]);

  useEffect(() => {
    setOpen(false);
  }, [pathname]);

  return (
    <header className="pointer-events-none fixed inset-x-0 top-4 z-50 px-4">
      <nav
        aria-label="Primary"
        className="pointer-events-auto mx-auto flex w-full max-w-[1180px] items-center justify-between gap-4 rounded-[20px] border border-line bg-[rgba(250,250,250,0.85)] px-4 py-2.5 shadow-[0_8px_30px_rgba(15,15,15,0.06)] backdrop-blur-xl sm:px-5"
      >
        <div className="flex items-center gap-6">
          <Link href="/" className="flex items-center gap-2.5">
            <span className="flex h-7 w-7 items-center justify-center rounded-[9px] bg-ink text-[13px] font-semibold tracking-[-0.04em] text-canvas">
              S
            </span>
            <span className="font-display text-[17px] font-medium tracking-[-0.03em]">Samantha</span>
          </Link>
          <div className="hidden items-center gap-1 md:flex">
            {LINKS.map((l) => (
              <Link
                key={l.href}
                href={l.href}
                className="rounded-full px-3.5 py-1.5 text-[13.5px] font-medium text-muted transition-colors hover:bg-surface hover:text-ink"
              >
                {l.label}
              </Link>
            ))}
          </div>
        </div>

        <div className="hidden items-center gap-2 md:flex">
          {user ? (
            <>
              <Link
                href="/admin"
                className="rounded-btn px-4 py-2 text-[13.5px] font-medium text-ink transition-colors hover:bg-surface"
              >
                {user.full_name?.split(" ")[0] || "My"}&rsquo;s Dashboard
              </Link>
              <Link
                href="/build"
                className="rounded-btn bg-ink px-4 py-2 text-[13.5px] font-medium text-canvas transition-transform hover:-translate-y-px active:translate-y-0"
              >
                New Receptionist
              </Link>
            </>
          ) : (
            <>
              <Link
                href="/auth"
                className="rounded-btn px-4 py-2 text-[13.5px] font-medium text-ink transition-colors hover:bg-surface"
              >
                Sign In
              </Link>
              <Link
                href="/build"
                className="rounded-btn bg-ink px-4 py-2 text-[13.5px] font-medium text-canvas transition-transform hover:-translate-y-px active:translate-y-0"
              >
                Build Your Receptionist
              </Link>
            </>
          )}
        </div>

        <button
          type="button"
          aria-label={open ? "Close menu" : "Open menu"}
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="flex h-9 w-9 items-center justify-center rounded-[12px] border border-line bg-white text-ink md:hidden"
        >
          {open ? <X size={18} strokeWidth={1.8} /> : <Menu size={18} strokeWidth={1.8} />}
        </button>
      </nav>

      {open && (
        <div className="pointer-events-auto mx-auto mt-2 w-full max-w-[1180px] rounded-[20px] border border-line bg-canvas p-3 shadow-[0_18px_40px_rgba(15,15,15,0.1)] md:hidden">
          <div className="flex flex-col gap-1">
            {LINKS.map((l) => (
              <Link
                key={l.href}
                href={l.href}
                className="rounded-[12px] px-3 py-2.5 text-[14px] font-medium text-ink hover:bg-surface"
              >
                {l.label}
              </Link>
            ))}
            <div className="my-2 h-px bg-line" />
            {user ? (
              <Link
                href="/admin"
                className="rounded-btn bg-ink px-4 py-2.5 text-center text-[14px] font-medium text-canvas"
              >
                Open My Dashboard
              </Link>
            ) : (
              <>
                <Link
                  href="/auth"
                  className="rounded-[12px] px-3 py-2.5 text-[14px] font-medium text-ink hover:bg-surface"
                >
                  Sign In
                </Link>
                <Link
                  href="/build"
                  className="rounded-btn bg-ink px-4 py-2.5 text-center text-[14px] font-medium text-canvas"
                >
                  Build Your Receptionist
                </Link>
              </>
            )}
          </div>
        </div>
      )}
    </header>
  );
}
