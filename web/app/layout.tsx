import type { Metadata } from "next";
import { DM_Sans, Inter, Roboto_Mono } from "next/font/google";
import SmoothScroll from "@/components/SmoothScroll";
import "lenis/dist/lenis.css";
import "./globals.css";

const dmSans = DM_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-dm-sans",
  display: "swap",
});

const inter = Inter({
  subsets: ["latin"],
  weight: ["400", "500", "600"],
  variable: "--font-inter",
  display: "swap",
});

const robotoMono = Roboto_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  variable: "--font-roboto-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Samantha — AI Voice Receptionist for any local business",
  description:
    "Deploy a custom AI voice receptionist in minutes. Answers every call, books appointments, and syncs your schedule 24/7.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${dmSans.variable} ${inter.variable} ${robotoMono.variable}`}>
      <body className="min-h-screen bg-canvas text-ink antialiased">
        <SmoothScroll />
        {children}
      </body>
    </html>
  );
}
