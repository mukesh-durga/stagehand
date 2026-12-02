import {
  Activity, ArrowRight, BookOpen, Boxes, Check, Cpu, Database, FlaskConical, Gauge, GitBranch, Github, LifeBuoy,
  Plug, ShieldCheck, Split, Timer, Workflow, X,
} from "lucide-react";
import { Link } from "react-router-dom";

import { Logo } from "@/components/brand/Logo";
import { Card } from "@/components/ui/card";
import { HeroRuntime } from "@/features/public/HeroRuntime";
import { REPO_URL } from "@/lib/config";
import { cn } from "@/lib/utils";

const nav = [
  { label: "Platform", href: "#platform" },
  { label: "Benchmarks", href: "#benchmarks" },
  { label: "Architecture", href: "#architecture" },
  { label: "Get started", href: "#start" },
];

/** Measured results with their conditions. Source: docs/ (see README "Measured results"). */
const PROOF = [
  { value: "120 / 120", label: "runs completed with workers SIGKILLed", context: "0 duplicate side effects · docs/experiments.md" },
  { value: "5,125 / 5,125", label: "runs terminal under 9 kills and 525 duplicate deliveries", context: "one ticket per side-effect run · docs/scalability.md" },
  { value: "3.3×", label: "throughput from 4-way branch parallelism", context: "one worker process, mock model latency · docs/experiments.md" },
  { value: "24 ms", label: "for an in-flight model call to return after cancel", context: "median of 6, local Ollama · docs/cancellation.md" },
];

const FEATURES = [
  { icon: LifeBuoy, title: "Durable execution", tag: "leases · fencing · checkpoints",
    body: "Runs survive worker crashes. A fenced lease admits one executor; completed steps are checkpointed and reused, and stale writes from a replaced worker are rejected." },
  { icon: Boxes, title: "Dynamic agents", tag: "tool loops · allowlists",
    body: "Agents choose tools at run time inside a bounded loop. The allowlist is fixed when the workflow is saved, so model output can never grant itself a tool." },
  { icon: Split, title: "Model routing", tag: "UCB · sliding window · rules",
    body: "Pluggable policies route each step between a light and a strong model from evaluated history, and every decision is traced with its scores." },
  { icon: Activity, title: "Observability", tag: "live traces · replay · diff",
    body: "Every node, model call, tool call, retry, checkpoint and recovery is an event. Watch it live over WebSocket, replay a run, or diff two runs node by node." },
  { icon: Gauge, title: "Budget governance", tag: "tokens · cost · steps · time",
    body: "Per-run budgets are reserved before each call and enforced atomically. Cancellation reaches in-flight model calls, not just the next step." },
  { icon: Plug, title: "Developer integrations", tag: "connectors · plugins · webhooks",
    body: "Versioned connector contracts, provider plugins and signed inbound webhooks. Egress is allowlisted, with DNS-rebinding protection." },
  { icon: Cpu, title: "Local models", tag: "Ollama · no API keys",
    body: "Runs entirely on free, local tooling: Ollama models, Postgres, Redis and ClickHouse. Commercial providers are optional, behind the same interface." },
  { icon: FlaskConical, title: "Reproducible benchmarks", tag: "harnesses in the repo",
    body: "Soak, saturation, crash-recovery and routing experiments ship with their harnesses and raw results, including the ones that did not go our way." },
];

const ARCH = [
  { icon: Workflow, name: "Web app", detail: "React · React Flow · live WebSocket traces" },
  { icon: ShieldCheck, name: "API", detail: "FastAPI · sessions · admission control · outbox" },
  { icon: Database, name: "Postgres", detail: "runs · checkpoints · receipts · leases" },
  { icon: GitBranch, name: "Redis streams", detail: "two lanes · consumer group · dead letters" },
  { icon: Cpu, name: "Workers", detail: "orchestrator · DAG scheduler · tool + model executors" },
  { icon: Activity, name: "ClickHouse", detail: "trace events · latency, cost and failure analytics" },
];

function SectionHeading({ eyebrow, title, body, id }: { eyebrow: string; title: string; body?: string; id?: string }) {
  return (
    <div className="mx-auto flex max-w-2xl flex-col items-center gap-3 text-center">
      <span className="eyebrow text-accent-foreground">{eyebrow}</span>
      <h2 id={id} className="text-3xl font-semibold tracking-tight md:text-4xl">{title}</h2>
      {body && <p className="text-md text-muted-foreground">{body}</p>}
    </div>
  );
}

const cta = "inline-flex h-11 items-center justify-center gap-2 rounded-md px-5 text-md font-medium transition-[background-color,border-color,transform] duration-fast active:translate-y-px focus-visible:outline-none focus-visible:shadow-focus";

export function LandingPage() {
  return (
    <div className="min-h-screen overflow-x-hidden bg-background text-foreground">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-3 focus:top-3 focus:z-50 focus:rounded-md focus:bg-surface-overlay focus:px-3 focus:py-2">Skip to content</a>
      <header className="sticky top-0 z-40 border-b border-border/60 bg-background/70 backdrop-blur-xl">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between px-4 md:px-6">
          <a href="#main" aria-label="Stagehand home"><Logo /></a>
          <nav aria-label="Sections" className="hidden items-center gap-6 md:flex">
            {nav.map((l) => <a key={l.href} href={l.href} className="text-sm text-muted-foreground transition-colors hover:text-foreground">{l.label}</a>)}
          </nav>
          <div className="flex items-center gap-2">
            <a href={REPO_URL} target="_blank" rel="noreferrer" aria-label="Source on GitHub" className="rounded-md p-2 text-muted-foreground hover:bg-surface-raised hover:text-foreground">
              <Github className="size-4" />
            </a>
            <Link to="/signin" className="hidden rounded-md px-3 py-1.5 text-sm text-muted-foreground hover:text-foreground sm:inline-flex">Sign in</Link>
            <Link to="/signup" className={cn(cta, "h-8 bg-primary px-3 text-sm text-primary-foreground hover:bg-primary/90")}>Start building</Link>
          </div>
        </div>
      </header>

      <main id="main">
        {/* Hero */}
        <section className="relative">
          <div aria-hidden="true" className="pointer-events-none absolute inset-0 bg-grid opacity-40 [mask-image:radial-gradient(ellipse_at_top,black,transparent_70%)]" />
          <div aria-hidden="true" className="pointer-events-none absolute left-1/2 top-[-180px] h-[420px] w-[820px] -translate-x-1/2 rounded-full bg-violet/20 blur-[120px]" />
          <div className="relative mx-auto flex max-w-6xl flex-col items-center gap-10 px-4 pb-16 pt-16 md:px-6 md:pt-24">
            <div className="flex max-w-3xl animate-fade-up flex-col items-center gap-6 text-center">
              <a href="#benchmarks" className="inline-flex items-center gap-2 rounded-full border border-border bg-surface/80 px-3 py-1 text-xs text-muted-foreground transition-colors hover:border-border-strong hover:text-foreground">
                <span className="size-1.5 rounded-full bg-success" /> Open source · runs on free local tooling <ArrowRight className="size-3" />
              </a>
              <h1 className="text-4xl font-semibold tracking-tight text-gradient sm:text-5xl md:text-6xl">The runtime for reliable AI agents.</h1>
              <p className="max-w-2xl text-md text-muted-foreground md:text-lg">
                Build, execute, observe and recover intelligent workflows with a durable orchestration engine.
              </p>
              <div className="flex flex-col gap-3 sm:flex-row">
                <Link to="/signup" className={cn(cta, "bg-primary text-primary-foreground shadow-glow hover:bg-primary/90")}>
                  Start building <ArrowRight className="size-4" />
                </Link>
                <a href="#start" className={cn(cta, "border border-border bg-surface/60 text-foreground hover:border-border-strong hover:bg-surface-raised")}>
                  <BookOpen className="size-4" /> Run it locally
                </a>
              </div>
            </div>
            <HeroRuntime className="w-full max-w-5xl animate-fade-up [animation-delay:120ms]" />
            <p className="max-w-3xl text-center text-xs text-subtle">
              Animated illustration of the event sequence the engine emits for a run with a worker crash. The numbers on this page below are measurements; this animation is not.
            </p>
          </div>
        </section>

        {/* Proof */}
        <section id="benchmarks" aria-labelledby="proof-title" className="border-y border-border bg-surface-sunken/60">
          <div className="mx-auto max-w-6xl px-4 py-14 md:px-6">
            <h2 id="proof-title" className="sr-only">Measured results</h2>
            <div className="grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-2 lg:grid-cols-4">
              {PROOF.map((p) => (
                <div key={p.label} className="flex flex-col gap-2 bg-background p-6">
                  <span className="font-mono text-3xl font-medium tracking-tight text-foreground">{p.value}</span>
                  <span className="text-sm text-muted-foreground">{p.label}</span>
                  <span className="mt-auto font-mono text-2xs text-subtle">{p.context}</span>
                </div>
              ))}
            </div>
            <p className="mt-4 text-center text-xs text-subtle">
              Measured on one Apple M3 Pro laptop, mostly with mock inference. These figures describe correctness under faults and relative costs, not production capacity.
            </p>
          </div>
        </section>

        {/* Platform */}
        <section id="platform" className="mx-auto max-w-6xl px-4 py-24 md:px-6">
          <SectionHeading eyebrow="Platform" title="Everything a production agent needs between the prompt and the side effect."
                          body="Stagehand is an engine first: the canvas, the traces and the dashboards are views onto what the runtime actually guarantees." />
          <div className="mt-14 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {FEATURES.map((f, i) => (
              <Card key={f.title} variant={i === 0 ? "accent" : "default"}
                    className={cn("group flex flex-col gap-3 p-5 transition-[border-color,transform] duration-base hover:-translate-y-0.5 hover:border-border-strong", i === 0 && "sm:col-span-2 lg:col-span-2")}>
                <div className="flex size-9 items-center justify-center rounded-lg border border-border bg-surface-raised text-accent-foreground shadow-e1">
                  <f.icon className="size-4" aria-hidden="true" />
                </div>
                <h3 className="text-md font-medium">{f.title}</h3>
                <p className="text-sm leading-relaxed text-muted-foreground">{f.body}</p>
                <span className="mt-auto font-mono text-2xs text-subtle">{f.tag}</span>
              </Card>
            ))}
          </div>
        </section>

        {/* Routing, honestly */}
        <section aria-labelledby="routing-title" className="border-y border-border bg-surface-sunken/60">
          <div className="mx-auto grid max-w-6xl items-center gap-10 px-4 py-20 md:grid-cols-2 md:px-6">
            <div className="flex flex-col gap-4">
              <span className="eyebrow text-accent-foreground">Model routing, measured honestly</span>
              <h2 id="routing-title" className="text-3xl font-semibold tracking-tight">Cheaper where it is safe. Reported where it is not.</h2>
              <p className="text-md text-muted-foreground">
                Two local Qwen models (0.5B and 3B) on 82 held-out synthetic tasks. Offline, the production UCB policy kept most of the strong model's quality at lower latency.
                Online, over 80 real steps, no learning policy beat simply always using the strong model, and the product says so.
              </p>
            </div>
            <div className="grid gap-3">
              <Card className="flex items-start gap-3 p-4">
                <Check className="mt-0.5 size-4 text-success" aria-hidden="true" />
                <div><p className="text-sm font-medium">Offline replay: 95.0% of the 3B model's quality at 26% lower latency</p>
                  <p className="text-xs text-subtle">production (still-exploring) UCB policy · docs/routing.md</p></div>
              </Card>
              <Card className="flex items-start gap-3 p-4">
                <X className="mt-0.5 size-4 text-warning" aria-hidden="true" />
                <div><p className="text-sm font-medium">Online, 80 steps: best learner 0.826 reward vs 0.844 for always-strong</p>
                  <p className="text-xs text-subtle">learning did not win here; the sliding-window policy adapted fastest (12.3 steps after a shift)</p></div>
              </Card>
              <Card className="flex items-start gap-3 p-4">
                <Timer className="mt-0.5 size-4 text-cyan" aria-hidden="true" />
                <div><p className="text-sm font-medium">~7 ms routing overhead per step</p>
                  <p className="text-xs text-subtle">no dollar savings are claimed: no commercial provider was called</p></div>
              </Card>
            </div>
          </div>
        </section>

        {/* Architecture */}
        <section id="architecture" className="mx-auto max-w-6xl px-4 py-24 md:px-6">
          <SectionHeading eyebrow="Architecture" title="Small, legible, and built to fail safely."
                          body="The API never executes workflows. It commits a run, publishes it, and returns. Workers execute, checkpoint and trace; any worker can take over any run." />
          <ol className="mt-14 grid gap-3 md:grid-cols-6">
            {ARCH.map((a, i) => (
              <li key={a.name} className="relative flex flex-col gap-2 rounded-xl border border-border bg-surface p-4 shadow-e1 md:min-h-[150px]">
                <span className="font-mono text-2xs text-subtle">0{i + 1}</span>
                <a.icon className="size-4 text-accent-foreground" aria-hidden="true" />
                <span className="text-sm font-medium">{a.name}</span>
                <span className="text-xs leading-relaxed text-muted-foreground">{a.detail}</span>
                {i < ARCH.length - 1 && <ArrowRight aria-hidden="true" className="absolute -right-3 top-1/2 z-10 hidden size-4 -translate-y-1/2 rounded-full bg-background text-subtle md:block" />}
              </li>
            ))}
          </ol>
        </section>

        {/* Get started */}
        <section id="start" aria-labelledby="start-title" className="border-t border-border bg-surface-sunken/60">
          <div className="mx-auto grid max-w-6xl gap-10 px-4 py-20 md:grid-cols-[1fr_1.2fr] md:px-6">
            <div className="flex flex-col gap-4">
              <span className="eyebrow text-accent-foreground">Get started</span>
              <h2 id="start-title" className="text-3xl font-semibold tracking-tight">Running locally in about ten minutes.</h2>
              <p className="text-md text-muted-foreground">No API keys, no paid services. Docker, Python 3.11+ and Node 20+. The full guide is in docs/release/QUICKSTART.md.</p>
              <div className="flex flex-wrap gap-3">
                <a href={REPO_URL} target="_blank" rel="noreferrer" className={cn(cta, "border border-border bg-surface text-foreground hover:border-border-strong")}>
                  <Github className="size-4" /> View the repository
                </a>
                <Link to="/signup" className={cn(cta, "bg-primary text-primary-foreground hover:bg-primary/90")}>Create an account</Link>
              </div>
            </div>
            <pre aria-label="Quick start commands" tabIndex={0} className="overflow-x-auto rounded-xl border border-border bg-background p-5 font-mono text-xs leading-6 text-muted-foreground shadow-e2">
{`# infrastructure
cp .env.example .env && make up && make health

# API  (terminal 1)
cd apps/api && python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/alembic upgrade head && .venv/bin/uvicorn app.main:app --port 8000

# worker  (terminal 2)
cd apps/worker && python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m worker.main

# web  (terminal 3)
cd apps/web && cp .env.example .env && npm ci && npm run dev`}
            </pre>
          </div>
        </section>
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
