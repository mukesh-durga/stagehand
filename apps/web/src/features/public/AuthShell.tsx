import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { Logo } from "@/components/brand/Logo";

/** Shared frame for sign in / sign up: grid backdrop, glow, logo, one card. */
export function AuthShell({ title, subtitle, children, footer }: { title: string; subtitle?: string; children: ReactNode; footer: ReactNode }) {
  return (
    <div className="relative flex min-h-screen items-center justify-center overflow-hidden bg-background px-4 py-12">
      <div aria-hidden="true" className="pointer-events-none absolute inset-0 bg-grid opacity-30 [mask-image:radial-gradient(ellipse_at_center,black,transparent_70%)]" />
      <div aria-hidden="true" className="pointer-events-none absolute -top-48 left-1/2 h-[30rem] w-[40rem] -translate-x-1/2 rounded-full bg-violet/15 blur-[110px]" />
      <div className="relative z-10 w-full max-w-sm animate-fade-up">
        <Link to="/" aria-label="Stagehand home" className="mb-8 flex justify-center"><Logo /></Link>
        <div className="rounded-2xl border border-border bg-surface/90 p-6 shadow-e3 backdrop-blur">
          <h1 className="text-center text-xl font-semibold tracking-tight">{title}</h1>
          {subtitle && <p className="mt-1 text-center text-sm text-muted-foreground">{subtitle}</p>}
          {children}
          <p className="mt-5 text-center text-sm text-muted-foreground">{footer}</p>
        </div>
        <p className="mt-6 text-center text-xs text-subtle">Local accounts only. Nothing is emailed; no payment details are collected.</p>
      </div>
    </div>
  );
}
