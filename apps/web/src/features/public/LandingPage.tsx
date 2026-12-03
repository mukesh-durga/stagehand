import {
  Activity, ArrowRight, ArrowUpRight, Cpu, Database, GitBranch, Github, ShieldCheck, Terminal, Workflow,
} from "lucide-react";
import { useState, type MouseEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { Logo } from "@/components/brand/Logo";
import { HeroRuntime } from "@/features/public/HeroRuntime";
import { BudgetMeters, LeaseTimeline, LocalModels, RoutingResult, StreamLanes, ToolLoop, WebhookSnippet } from "@/features/public/landing/visuals";
import { useReveal } from "@/hooks/useReveal";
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
  { value: "120 / 120", label: "runs completed with workers SIGKILLed", context: "0 duplicate side effects", source: "docs/experiments.md" },
  { value: "5,125 / 5,125", label: "runs terminal under 9 kills and 525 duplicate deliveries", context: "one ticket per side-effect run", source: "docs/scalability.md" },
  { value: "3.3×", label: "throughput from 4-way branch parallelism", context: "one worker process, mock model latency", source: "docs/experiments.md" },
  { value: "24 ms", label: "for an in-flight model call to return after cancel", context: "median of 6, local Ollama", source: "docs/cancellation.md" },
];

const ARCH = [
  { icon: Workflow, name: "Web app", detail: "React Flow canvas, live WebSocket traces", kind: "kind-input" },
  { icon: ShieldCheck, name: "API", detail: "sessions, admission control, outbox", kind: "kind-output" },
  { icon: Database, name: "Postgres", detail: "runs, checkpoints, receipts, leases", kind: "kind-run" },
  { icon: GitBranch, name: "Redis streams", detail: "two lanes, consumer group, dead letters", kind: "kind-router" },
  { icon: Cpu, name: "Workers", detail: "orchestrator, DAG scheduler, executors", kind: "kind-agent" },
  { icon: Activity, name: "ClickHouse", detail: "trace events and analytics", kind: "kind-tool" },
];

const PREVIEWS = [
  { id: "debugger", label: "Run debugger", src: "/previews/debugger.jpg", alt: "Screenshot of the Stagehand run debugger: the execution timeline of a real local run, with model and tool spans." },
  { id: "builder", label: "Workflow builder", src: "/previews/builder.jpg", alt: "Screenshot of the Stagehand workflow builder: a workflow graph on the canvas with the node inspector open." },
  { id: "dashboard", label: "Command center", src: "/previews/dashboard.jpg", alt: "Screenshot of the Stagehand dashboard: run outcomes, latency, models and runtime health for the demo account." },
] as const;

const pill = "inline-flex h-11 items-center justify-center gap-2 rounded-full px-6 text-md font-medium transition-[background-color,border-color,transform,box-shadow] duration-fast active:translate-y-px focus-visible:outline-none focus-visible:shadow-focus";

/** A panel whose border lights up under the pointer. */
function Spot({ className, children, ...rest }: { className?: string; children: ReactNode } & React.HTMLAttributes<HTMLDivElement>) {
  const onMove = (e: MouseEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    e.currentTarget.style.setProperty("--mx", `${e.clientX - r.left}px`);
    e.currentTarget.style.setProperty("--my", `${e.clientY - r.top}px`);
  };
  return <div onMouseMove={onMove} className={cn("spot panel relative overflow-hidden", className)} {...rest}>{children}</div>;
}

function Feature({ index, name, title, body, children, stat, className, delay = 0 }: {
  index: string; name: string; title: string; body: string; children: (seen: boolean) => ReactNode;
  stat?: { value: string; label: string }; className?: string; delay?: number;
}) {
  const { ref, props, seen } = useReveal<HTMLElement>(delay);
  return (
    <article ref={ref} {...props} className={className}>
      <Spot className="flex h-full flex-col gap-5 p-6 md:p-7">
        <div className="flex flex-col gap-2.5">
          <span className="index-label"><b>{index}</b><span aria-hidden="true">/</span>{name}</span>
          <h3 className="text-xl font-semibold tracking-tight text-foreground">{title}</h3>
          <p className="max-w-prose text-sm leading-relaxed text-muted-foreground">{body}</p>
        </div>
        <div className="mt-auto flex flex-col gap-4">
          {children(seen)}
          {stat && (
            <p className="flex items-baseline gap-3 border-t border-border pt-4">
              <span className="whitespace-nowrap font-mono text-2xl font-medium tracking-tight text-foreground">{stat.value}</span>
              <span className="text-xs leading-snug text-muted-foreground">{stat.label}</span>
            </p>
          )}
        </div>
      </Spot>
    </article>
  );
}

function SectionHeading({ index, eyebrow, title, body, id }: { index: string; eyebrow: string; title: string; body?: string; id?: string }) {
  const { ref, props } = useReveal<HTMLDivElement>();
  return (
    <div ref={ref} {...props} className="flex max-w-2xl flex-col gap-4">
      <span className="index-label"><b>{index}</b><span aria-hidden="true">/</span>{eyebrow}</span>
      <h2 id={id} className="text-3xl font-semibold tracking-[-0.035em] md:text-[2.75rem] md:leading-[1.08]">{title}</h2>
      {body && <p className="text-md leading-relaxed text-muted-foreground">{body}</p>}
    </div>
  );
}

/** Real screenshots of the running product, switched by tab. */
function ProductPreview() {
  const [tab, setTab] = useState<(typeof PREVIEWS)[number]["id"]>("debugger");
  const { ref, props } = useReveal<HTMLDivElement>(80);
  return (
    <div ref={ref} {...props} className="relative">
      <div aria-hidden="true" className="pointer-events-none absolute -inset-x-8 -top-10 bottom-10 rounded-[40px] bg-[radial-gradient(60%_60%_at_50%_0%,hsl(var(--violet)/0.22),transparent_70%)] blur-2xl" />
      <div className="relative overflow-hidden rounded-2xl border border-white/[0.08] bg-surface-sunken shadow-e3">
        <div className="flex items-center gap-3 border-b border-border px-4 py-2.5">
          <span className="hidden gap-1.5 sm:flex" aria-hidden="true">
            <span className="size-2.5 rounded-full bg-border-strong" /><span className="size-2.5 rounded-full bg-border-strong" /><span className="size-2.5 rounded-full bg-border-strong" />
          </span>
          <div role="tablist" aria-label="Product screenshots" className="segmented">
            {PREVIEWS.map((p) => (
              <button key={p.id} role="tab" id={`preview-tab-${p.id}`} aria-selected={tab === p.id} aria-controls="preview-panel" onClick={() => setTab(p.id)}>{p.label}</button>
            ))}
          </div>
          <span className="ml-auto hidden font-mono text-2xs text-subtle md:inline">screenshot · real local run</span>
        </div>
        <div id="preview-panel" role="tabpanel" aria-labelledby={`preview-tab-${tab}`} className="relative aspect-[16/10] bg-background">
          {PREVIEWS.map((p) => (
            <img key={p.id} src={p.src} alt={tab === p.id ? p.alt : ""} aria-hidden={tab === p.id ? undefined : true} loading="lazy" decoding="async" width={1600} height={1000}
                 className={cn("absolute inset-0 size-full object-cover object-top transition-opacity duration-slow", tab === p.id ? "opacity-100" : "opacity-0")} />
          ))}
        </div>
      </div>
    </div>
  );
}

function Proof() {
  const { ref, props } = useReveal<HTMLDivElement>();
  return (
    <div ref={ref} {...props}>
      <dl className="grid border-t border-border sm:grid-cols-2 lg:grid-cols-4">
        {PROOF.map((p) => (
          <div key={p.label} className="flex flex-col gap-2 border-b border-border px-1 py-7 sm:px-6 sm:odd:border-r lg:border-r lg:first:pl-0 lg:last:border-r-0">
            <dd className="whitespace-nowrap font-mono text-[1.75rem] font-medium leading-none tracking-[-0.05em] text-foreground">{p.value}</dd>
            <dt className="text-sm leading-snug text-muted-foreground">{p.label}</dt>
            <dd className="mt-auto pt-3 font-mono text-2xs leading-relaxed text-subtle">{p.context}<br />{p.source}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-5 max-w-3xl text-xs leading-relaxed text-subtle">
        Measured on one Apple M3 Pro laptop, mostly with mock inference. These figures describe correctness under faults and relative costs, not production capacity.
      </p>
    </div>
  );
}

function Architecture() {
  const { ref, props, seen } = useReveal<HTMLOListElement>(80);
  return (
    <ol ref={ref} {...props} className="relative mt-14 grid gap-x-3 gap-y-8 sm:grid-cols-3 lg:grid-cols-6">
      <li aria-hidden="true" className="pointer-events-none absolute inset-x-[8%] top-6 hidden h-px overflow-hidden bg-border lg:block">
        <span className={cn("absolute inset-y-0 w-1/3 bg-gradient-to-r from-transparent via-violet to-transparent", seen && "motion-safe:animate-sweep")} />
      </li>
      {ARCH.map((a, i) => (
        <li key={a.name} className={cn("relative flex flex-col items-start gap-3 lg:items-center lg:text-center", a.kind)}>
          <span className="relative flex size-12 items-center justify-center rounded-2xl border border-kind/35 bg-surface-raised text-kind shadow-e2">
            <a.icon className="size-5" aria-hidden="true" />
          </span>
          <span className="font-mono text-2xs text-subtle">0{i + 1}</span>
          <span className="-mt-2 text-sm font-medium">{a.name}</span>
          <span className="-mt-2 text-xs leading-relaxed text-muted-foreground lg:max-w-[150px]">{a.detail}</span>
        </li>
      ))}
    </ol>
  );
}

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
                <span className="size-1.5 rounded-full bg-success" /> Open source · runs on free local tooling
                <ArrowRight className="size-3 transition-transform duration-base group-hover:translate-x-0.5" />
              </a>
              <h1 className="text-balance text-[2.6rem] font-semibold leading-[1.02] tracking-[-0.045em] sm:text-6xl md:text-[5rem]">
                <span className="bg-gradient-to-b from-white to-white/75 bg-clip-text text-transparent">The runtime for </span>
                <span className="text-gradient">reliable AI agents.</span>
              </h1>
              <p className="max-w-2xl text-balance text-md leading-relaxed text-muted-foreground md:text-lg">
                Build, execute, observe and recover intelligent workflows with a durable orchestration engine.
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
              Animated illustration of the event sequence the engine emits for a run with a worker crash. The numbers on this page below are measurements; this animation is not.
            </p>
          </div>
        </section>

        {/* Verified results */}
        <section id="benchmarks" aria-labelledby="proof-title" className="mx-auto max-w-6xl px-4 pb-8 pt-6 md:px-6">
          <div className="mb-8 flex flex-wrap items-end justify-between gap-4">
            <SectionHeading index="01" eyebrow="Measured, not promised" id="proof-title" title="Correct under faults, with the harness in the repo." />
            <a href={`${REPO_URL}/tree/main/docs`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 text-sm text-muted-foreground transition-colors hover:text-foreground">
              Methods and raw results <ArrowUpRight className="size-3.5" />
            </a>
          </div>
          <Proof />
        </section>

        {/* Platform */}
        <section id="platform" className="mx-auto max-w-6xl px-4 py-24 md:px-6">
          <SectionHeading index="02" eyebrow="Platform" title="Everything a production agent needs between the prompt and the side effect."
                          body="Stagehand is an engine first: the canvas, the traces and the dashboards are views onto what the runtime actually guarantees." />
          <div className="mt-14 grid gap-4 lg:grid-cols-12">
            <Feature className="lg:col-span-7" index="01" name="Durable execution" title="Runs survive worker crashes."
                     body="A fenced lease admits one executor. Completed steps are checkpointed and reused, and stale writes from a replaced worker are rejected."
                     stat={{ value: "120 / 120", label: "runs completed with workers SIGKILLed mid-run, 0 duplicate side effects" }}>
              {(seen) => <LeaseTimeline seen={seen} />}
            </Feature>
            <Feature className="lg:col-span-5" index="02" name="Model routing" delay={80} title="Cheaper where it is safe. Reported where it is not."
                     body="Pluggable policies route each step between a light and a strong local model from evaluated history. Every decision is traced with its scores.">
              {(seen) => <RoutingResult seen={seen} />}
            </Feature>

            <Feature className="lg:col-span-4" index="03" name="Dynamic tool calling" title="Agents choose tools. They cannot grant them."
                     body="Tools are picked at run time inside a bounded loop. The allowlist is fixed when the workflow is saved.">
              {() => <ToolLoop />}
            </Feature>
            <Feature className="lg:col-span-4" index="04" name="Distributed execution" delay={80} title="Any worker can take any run."
                     body="The API commits a run and returns. Workers claim it from a Redis stream, execute branches in parallel and checkpoint as they go."
                     stat={{ value: "3.3×", label: "throughput from 4-way branch parallelism (one worker, mock latency)" }}>
              {() => <StreamLanes />}
            </Feature>
            <Feature className="lg:col-span-4" index="05" name="Local model inference" delay={160} title="No API keys. No bill."
                     body="Runs entirely on Ollama, Postgres, Redis and ClickHouse. Commercial providers are optional, behind the same interface.">
              {(seen) => <LocalModels seen={seen} />}
            </Feature>
          </div>

          {/* Observability: the product itself */}
          <div className="mt-24 grid items-end gap-8 lg:grid-cols-[1fr_1.1fr]">
            <SectionHeading index="06" eyebrow="Observability" title="Every step is an event you can watch, replay and compare."
                            body="Model calls, tool calls, routing decisions, retries, checkpoints and recoveries stream live over WebSocket. Open any run as a timeline, replay it, or diff two runs node by node." />
            <ul className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm text-muted-foreground sm:grid-cols-3">
              {["Live trace stream", "Span timeline", "Replay", "Run comparison", "Evaluations", "Recovery history"].map((t) => (
                <li key={t} className="flex items-center gap-2 border-t border-border pt-3"><span className="size-1 rounded-full bg-violet" />{t}</li>
              ))}
            </ul>
          </div>
          <div className="mt-10"><ProductPreview /></div>

          <div className="mt-24 grid gap-4 lg:grid-cols-12">
            <Feature className="lg:col-span-5" index="07" name="Runtime governance" title="Budgets are reserved before the call, not counted after."
                     body="Per-run limits on tokens, cost, agent steps and time are enforced atomically. Cancellation reaches an in-flight model call, not just the next step."
                     stat={{ value: "24 ms", label: "median for an in-flight model call to return after cancel (6 runs, local Ollama)" }}>
              {(seen) => <BudgetMeters seen={seen} />}
            </Feature>
            <Feature className="lg:col-span-7" index="08" name="Developer integrations" delay={80} title="Versioned contracts at every boundary."
                     body="Connectors declare their safety class, provider plugins sit behind one interface, and inbound webhooks are HMAC-signed with replay protection. Egress is allowlisted. The bundled connectors talk to local mock systems that ship with the repo.">
              {() => <WebhookSnippet />}
            </Feature>
          </div>
        </section>

        {/* Architecture */}
        <section id="architecture" className="border-y border-border bg-surface-sunken/50">
          <div className="mx-auto max-w-6xl px-4 py-24 md:px-6">
            <SectionHeading index="03" eyebrow="Architecture" title="Small, legible, and built to fail safely."
                            body="The API never executes workflows. It commits a run, publishes it, and returns. Workers execute, checkpoint and trace; any worker can take over any run." />
            <Architecture />
          </div>
        </section>

        {/* Get started */}
        <section id="start" aria-labelledby="start-title" className="relative overflow-hidden">
          <div aria-hidden="true" className="prism prism-low" />
          <div className="relative mx-auto grid max-w-6xl gap-10 px-4 py-24 md:px-6 lg:grid-cols-[1fr_1.25fr]">
            <div className="flex flex-col gap-5">
              <SectionHeading index="04" eyebrow="Get started" id="start-title" title="Running locally in about ten minutes."
                              body="No API keys, no paid services. Docker, Python 3.11+ and Node 20+. The full guide is in docs/release/QUICKSTART.md." />
              <div className="flex flex-wrap gap-3">
                <Link to="/signup" className={cn(pill, "bg-foreground text-background hover:bg-white")}>Create an account <ArrowRight className="size-4" /></Link>
                <a href={REPO_URL} target="_blank" rel="noreferrer" className={cn(pill, "border border-white/10 bg-background/60 text-foreground backdrop-blur hover:border-white/25")}>
                  <Github className="size-4" /> View the repository
                </a>
              </div>
            </div>
            <div className="overflow-hidden rounded-2xl border border-white/[0.08] bg-background/80 shadow-e3 backdrop-blur">
              <div className="flex items-center gap-2 border-b border-border px-4 py-2.5 font-mono text-2xs text-subtle">
                <Terminal className="size-3.5" aria-hidden="true" /> quick start
              </div>
              <pre aria-label="Quick start commands" tabIndex={0} className="overflow-x-auto p-5 font-mono text-xs leading-6 text-muted-foreground">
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

function Crosshair({ className }: { className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 21 21" className={cn("absolute size-[21px] -translate-x-1/2 text-muted-foreground/70", className)}>
      <path d="M10.5 0v21M0 10.5h21" stroke="currentColor" strokeWidth="1" />
    </svg>
  );
}
