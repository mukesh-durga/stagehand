import { ArrowRight, Github, Terminal } from "lucide-react";
import { lazy, Suspense } from "react";
import { Link } from "react-router-dom";

import { Logo } from "@/components/brand/Logo";
import { HeroRuntime } from "@/features/public/HeroRuntime";
import { pill } from "@/features/public/landing/pill";
import { REPO_URL } from "@/lib/config";
import { cn } from "@/lib/utils";

const LandingSections = lazy(() => import("@/features/public/landing/Sections"));

const nav = [
  { label: "Platform", href: "#platform" },
  { label: "Multimodal", href: "#multimodal" },
  { label: "Benchmarks", href: "#benchmarks" },
  { label: "Architecture", href: "#architecture" },
  { label: "Get started", href: "#start" },
];

export function LandingPage() {
  return (
    <div className="min-h-screen overflow-x-hidden bg-background text-foreground">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-3 focus:top-3 focus:z-50 focus:rounded-md focus:bg-surface-overlay focus:px-3 focus:py-2">Skip to content</a>

      <header className="sticky top-0 z-40 px-3 pt-3">
        <div className="mx-auto flex h-12 max-w-5xl items-center justify-between rounded-full border border-white/[0.08] bg-background/65 pl-4 pr-1.5 shadow-e2 backdrop-blur-xl">
          <a href="#main" aria-label="Stagehand home"><Logo /></a>
          <nav aria-label="Sections" className="hidden items-center gap-1 md:flex">
            {nav.map((l) => <a key={l.href} href={l.href} className="rounded-full px-3 py-1.5 text-sm text-muted-foreground transition-colors hover:bg-white/[0.05] hover:text-foreground">{l.label}</a>)}
          </nav>
          <div className="flex items-center gap-1">
            <a href={REPO_URL} target="_blank" rel="noreferrer" aria-label="Source on GitHub" className="rounded-full p-2 text-muted-foreground transition-colors hover:bg-white/[0.05] hover:text-foreground">
              <Github className="size-4" />
            </a>
            <Link to="/signin" className="hidden rounded-full px-3 py-1.5 text-sm text-muted-foreground transition-colors hover:text-foreground sm:inline-flex">Sign in</Link>
            <Link to="/signup" className={cn(pill, "h-9 bg-foreground px-4 text-sm text-background hover:bg-white")}>Start building</Link>
          </div>
        </div>
      </header>

      <main id="main">
        {/* Hero: a framed grid with the runtime rising out of a single light */}
        <section className="relative -mt-[60px] pt-[60px]">
          <div aria-hidden="true" className="pointer-events-none absolute inset-0 overflow-hidden">
            <div className="absolute inset-x-0 top-0 mx-auto h-full max-w-6xl border-x border-border/50 bg-grid-lg [mask-image:linear-gradient(to_bottom,transparent,black_12%,black_55%,transparent_96%)]" />
            <div className="prism" />
          </div>
          <div className="relative mx-auto flex max-w-6xl flex-col items-center gap-12 px-4 pb-20 pt-16 md:px-6 md:pt-24">
            <Crosshair className="left-0 top-10 hidden lg:block" />
            <Crosshair className="right-0 top-10 hidden translate-x-1/2 lg:block" />
            <div className="flex max-w-4xl animate-fade-up flex-col items-center gap-7 text-center">
              <a href="#benchmarks" className="group inline-flex items-center gap-2 rounded-full border border-white/10 bg-white/[0.03] px-3.5 py-1 text-xs text-muted-foreground backdrop-blur transition-colors hover:border-white/20 hover:text-foreground">
                <span className="size-1.5 rounded-full bg-success" /> Open source · text, vision, documents and speech on free local models
                <ArrowRight className="size-3 transition-transform duration-base group-hover:translate-x-0.5" />
              </a>
              <h1 className="text-balance text-[2.6rem] font-semibold leading-[1.02] tracking-[-0.045em] sm:text-6xl md:text-[5rem]">
                <span className="bg-gradient-to-b from-white to-white/75 bg-clip-text text-transparent">The runtime for </span>
                <span className="text-gradient">reliable AI agents.</span>
              </h1>
              <p className="max-w-2xl text-balance text-md leading-relaxed text-muted-foreground md:text-lg">
                A distributed, multimodal agent runtime. Build workflows that read text, images, documents and speech, then run,
                observe and recover them on a durable orchestration engine.
              </p>
              <div className="flex flex-col gap-3 sm:flex-row">
                <Link to="/signup" className={cn(pill, "bg-foreground text-background shadow-[0_0_0_1px_hsl(0_0%_100%/0.2),0_12px_40px_-12px_hsl(var(--violet)/0.7)] hover:bg-white")}>
                  Start building <ArrowRight className="size-4" />
                </Link>
                <a href="#start" className={cn(pill, "border border-white/10 bg-background/60 text-foreground backdrop-blur hover:border-white/25 hover:bg-surface-raised")}>
                  <Terminal className="size-4" /> Run it locally
                </a>
              </div>
            </div>
            <HeroRuntime className="w-full max-w-5xl animate-fade-up [animation-delay:140ms]" />
            <p className="max-w-3xl text-center text-xs text-subtle">
              Animated illustration of the event sequence the engine emits for a run with attached files and a worker crash. The numbers on this page below are measurements; this animation is not.
            </p>
          </div>
        </section>

        {/* Everything below the hero loads as its own chunk, right after first paint. */}
        <Suspense fallback={<div className="min-h-screen" aria-busy="true" />}>
          <LandingSections />
        </Suspense>
      </main>

      <footer className="border-t border-border">
        <div className="mx-auto flex max-w-6xl flex-col gap-4 px-4 py-8 text-sm text-subtle md:flex-row md:items-center md:justify-between md:px-6">
          <Logo />
          <p>No customer logos, no invented numbers: every figure above links to its method in the repository.</p>
          <div className="flex gap-4">
            <a href={REPO_URL} target="_blank" rel="noreferrer" className="hover:text-foreground">GitHub</a>
            <Link to="/signin" className="hover:text-foreground">Sign In</Link>
            <Link to="/signup" className="hover:text-foreground">Sign Up</Link>
          </div>
        </div>
      </footer>
    </div>
  );
}

function Crosshair({ className }: { className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 21 21" className={cn("absolute size-[21px] -translate-x-1/2 text-muted-foreground/70", className)}>
      <path d="M10.5 0v21M0 10.5h21" stroke="currentColor" strokeWidth="1" />
    </svg>
  );
}
