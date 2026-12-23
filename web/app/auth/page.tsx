"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import Nav from "@/components/Nav";
import { api } from "@/lib/api";

export default function AuthPage() {
  const router = useRouter();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("mode") === "register") setMode("register");
    api
      .me()
      .then((r) => {
        if (r.authenticated) router.replace("/admin");
      })
      .catch(() => {});
  }, [router]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      if (mode === "register") {
        await api.register(email.trim(), fullName.trim(), password);
      } else {
        await api.login(email.trim(), password);
      }
      router.push("/admin");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
      setBusy(false);
    }
  };

  return (
    <>
      <Nav />
      <main className="mx-auto flex w-full max-w-[460px] flex-col px-4 pb-20 pt-36">
        <div className="panel p-7 sm:p-8">
          <h1 className="display-tight text-[38px] text-ink">
            {mode === "register" ? "Create your account" : "Welcome back"}
          </h1>
          <p className="mt-2.5 text-[14px] leading-[1.5] text-muted">
            {mode === "register"
              ? "Save your receptionist, get a live link, and manage bookings from your dashboard."
              : "Sign in to open your receptionist dashboard."}
          </p>

          <div className="mt-6 flex gap-1 rounded-full bg-surface p-1">
            {(["login", "register"] as const).map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => {
                  setMode(m);
                  setError("");
                }}
                className={`flex-1 rounded-full px-3 py-2 text-[13px] font-medium transition-colors ${
                  mode === m ? "bg-ink text-canvas" : "text-muted hover:text-ink"
                }`}
              >
                {m === "login" ? "Sign In" : "Create Account"}
              </button>
            ))}
          </div>

          <form onSubmit={submit} className="mt-5 flex flex-col gap-3.5">
            {mode === "register" && (
              <label className="flex flex-col gap-1.5 text-[13px] font-medium text-ink">
                Full name
                <input
                  type="text"
                  required
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Your name"
                  autoComplete="name"
                  className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14.5px] font-normal outline-none focus:border-ink"
                />
              </label>
            )}
            <label className="flex flex-col gap-1.5 text-[13px] font-medium text-ink">
              Email
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="owner@yourbusiness.com"
                autoComplete="email"
                className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14.5px] font-normal outline-none focus:border-ink"
              />
            </label>
            <label className="flex flex-col gap-1.5 text-[13px] font-medium text-ink">
              Password
              <input
                type="password"
                required
                minLength={6}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="At least 6 characters"
                autoComplete={mode === "register" ? "new-password" : "current-password"}
                className="h-11 rounded-input border border-line bg-canvas px-3.5 text-[14.5px] font-normal outline-none focus:border-ink"
              />
            </label>
            {error && (
              <p role="alert" className="rounded-[10px] bg-[#FDECEC] px-3 py-2 text-[12.5px] text-[#8F1D1D]">
                {error}
              </p>
            )}
            <button
              type="submit"
              disabled={busy}
              className="mt-1 h-11 rounded-btn bg-ink text-[14px] font-medium text-canvas transition-transform hover:-translate-y-px disabled:opacity-60"
            >
              {busy ? "Please wait…" : mode === "register" ? "Create account" : "Sign in"}
            </button>
          </form>
        </div>

        <p className="mt-6 text-center text-[13px] text-muted">
          Just exploring?{" "}
          <Link href="/build" className="font-medium text-ink underline underline-offset-4">
            Try the builder without an account
          </Link>
        </p>
      </main>
    </>
  );
}
