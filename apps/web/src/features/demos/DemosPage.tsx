import {
  Ban, Bot, Coins, GitBranch, HeartPulse, Loader2, PlayCircle, ShieldCheck, Split, Terminal, TicketCheck,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { StatusPill, toExecState } from "@/components/ui/status";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { ApiError, cancelRun, cloneTemplate, createRun, getRun, getRunTrace, listWorkflows } from "@/lib/api";
import { FINAL_STATUSES, reduceNodeStates } from "@/lib/runTrace";
import type { Workflow, WorkflowRun } from "@/types";

import { RECORDED } from "./recorded";

/** Synthetic support messages, the same set the recorded demo used (run_reference_workflows.py). */
const MESSAGES = [
  "Checkout returns HTTP 500 for every customer since the 14:00 deploy.",
  "I was charged twice for the March subscription.",
  "I can't log in after resetting my password.",
  "The mobile app crashes when I open the settings screen.",
  "Please refund the unused months of my annual plan.",
  "Do you have an office in Lisbon?",
];

const DEMO_PREFIX = "Demo · ";

/** Reuse the demo copy of a template, or clone one. Never touches other workflows. */
async function demoWorkflow(slug: string, name: string): Promise<Workflow> {
  const full = DEMO_PREFIX + name;
  const existing = (await listWorkflows()).find((w) => w.name === full);
  return existing ?? cloneTemplate(slug, { name: full, description: `Created by the Demos page from the ${slug} template.` });
}

function useAction() {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const run = useCallback(async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The demo could not start. Is the API reachable?");
    } finally {
      setBusy(null);
    }
  }, []);
  return { busy, error, run };
}

function DemoCard({ letter, title, icon, summary, shows, children, testId }: {
  letter: string; title: string; icon: ReactNode; summary: string; shows: string[]; children: ReactNode; testId: string;
}) {
  return (
    <Card className="flex min-w-0 flex-col" data-testid={testId}>
      <CardHeader>
        <div className="flex items-center gap-3">
          <span className="flex size-9 items-center justify-center rounded-xl bg-violet/10 text-accent-foreground ring-1 ring-inset ring-violet/25">{icon}</span>
          <div>
            <span className="eyebrow">Demonstration {letter}</span>
            <CardTitle className="text-base">{title}</CardTitle>
          </div>
        </div>
        <CardDescription className="mt-2">{summary}</CardDescription>
        <ul className="mt-2 flex flex-wrap gap-1.5">
          {shows.map((s) => <li key={s}><Badge variant="outline">{s}</Badge></li>)}
        </ul>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">{children}</CardContent>
    </Card>
  );
}

/** A dated recording. `source` says what answered the model calls in it. */
function Recorded({ source, children }: { source: string; children: ReactNode }) {
  return (
    <div className="rounded-lg border border-border bg-surface-sunken p-3 text-xs leading-relaxed text-muted-foreground">
      <span className="eyebrow mb-1.5 block">Recorded 2026-12-01 · {source}</span>
      {children}
    </div>
  );
}

function Command({ children }: { children: string }) {
  return (
    <pre tabIndex={0} className="overflow-x-auto rounded-lg border border-border bg-surface-sunken px-3 py-2 font-mono text-2xs text-muted-foreground"><Terminal className="mr-1.5 inline size-3 text-subtle" />{children}</pre>
  );
}

interface RoutedRun { message: string; run: WorkflowRun; model?: string; reason?: string }

/** Demonstration C: queue a batch and watch the router choose per task. */
function RoutingBatch() {
  const { busy, error, run } = useAction();
  const [rows, setRows] = useState<RoutedRun[]>([]);
  const timer = useRef<number | null>(null);

  const poll = useCallback(async (current: RoutedRun[]) => {
    const next = await Promise.all(current.map(async (r) => {
      if (FINAL_STATUSES.has(r.run.status) && r.model !== undefined) return r;
      const fresh = await getRun(r.run.id);
      if (!FINAL_STATUSES.has(fresh.status)) return { ...r, run: fresh };
      const states = reduceNodeStates({}, await getRunTrace(fresh.id));
      const routed = Object.values(states).find((s) => s.routing);
      return { ...r, run: fresh, model: routed?.routing?.selected ?? "", reason: routed?.routing?.reason };
    }));
    setRows(next);
    if (next.some((r) => !FINAL_STATUSES.has(r.run.status) || r.model === undefined)) {
      timer.current = window.setTimeout(() => void poll(next), 1500);
    }
  }, []);
  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current); }, []);

  const start = () => run("batch", async () => {
    const wf = await demoWorkflow("support-incident-triage", "Incident triage");
    const created: RoutedRun[] = [];
    for (const message of MESSAGES) created.push({ message, run: await createRun(wf.id, { message }) });
    setRows(created);
    void poll(created);
  });

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" onClick={start} loading={busy === "batch"}><Split className="size-3.5" /> Route {MESSAGES.length} tasks</Button>
        <Link to="/routing" className="text-xs text-muted-foreground underline hover:text-foreground">measured results and the UCB explainer</Link>
      </div>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      {rows.length > 0 && (
        <div className="min-w-0 overflow-x-auto" tabIndex={0}>
          <Table>
            <THead><TR><TH>Task</TH><TH>Status</TH><TH>Model chosen</TH></TR></THead>
            <TBody>
              {rows.map((r) => (
                <TR key={r.run.id}>
                  <TD className="max-w-[240px] truncate text-xs" title={r.message}><Link to={`/runs/${r.run.id}`} className="hover:underline">{r.message}</Link></TD>
                  <TD><StatusPill state={toExecState(r.run.status)} label={r.run.status} /></TD>
                  <TD className="font-mono text-xs" title={r.reason}>{r.model === undefined ? <Loader2 className="size-3 animate-spin text-subtle" /> : r.model || "—"}</TD>
                </TR>
              ))}
            </TBody>
          </Table>
          <p className="mt-2 text-2xs text-subtle">
            The router learns only from evaluated runs. Until rewards arrive, decisions are exploratory: this batch shows choices, not quality.
            Open a run and use <em>Run eval</em> to feed the router.
          </p>
        </div>
      )}
    </div>
  );
}

export function DemosPage() {
  const navigate = useNavigate();
  const { busy, error, run } = useAction();
  const t = RECORDED.triage;
  const r = RECORDED.recovery;

  const triage = () => run("triage", async () => {
    const wf = await demoWorkflow("support-incident-triage", "Incident triage");
    const created = await createRun(wf.id, { message: MESSAGES[0] });
    navigate(`/runs/${created.id}`);
  });
  const budget = () => run("budget", async () => {
    const wf = await demoWorkflow("support-incident-triage", "Incident triage");
    const created = await createRun(wf.id, { message: MESSAGES[1] }, { max_cost_usd: 0.000001 });
    navigate(`/runs/${created.id}`);
  });
  const cancel = () => run("cancel", async () => {
    const wf = await demoWorkflow("resilient-ops-runbook", "Resilient ops runbook");
    const created = await createRun(wf.id, { alert: "p99 latency above 2s on checkout" });
    await cancelRun(created.id);
    navigate(`/runs/${created.id}`);
  });
  const recovery = () => run("recovery", async () => {
    const wf = await demoWorkflow("resilient-ops-runbook", "Resilient ops runbook");
    const created = await createRun(wf.id, { alert: "p99 latency above 2s on checkout" });
    navigate(`/runs/${created.id}`);
  });

  return (
    <div className="mx-auto flex max-w-7xl flex-col gap-6">
      <div className="flex flex-col gap-1">
        <span className="index-label"><b>Observe</b><span aria-hidden="true">/</span>Demonstrations</span>
        <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">See the runtime work</h1>
        <p className="max-w-3xl text-sm text-muted-foreground">
          Four guided demonstrations on the reference workflows. Live buttons run on this deployment with whatever provider the worker is configured
          for; with no model configured, the deterministic mock provider answers at no cost, so no paid provider is needed. Anything that would need to
          kill a process is shown as a clearly marked recording, with the command to reproduce it on isolated workers.
        </p>
      </div>

      {error && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">{error}</p>}

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-2">
        <DemoCard
          letter="A" testId="demo-triage" title="Intelligent incident triage" icon={<Bot className="size-4" />}
          summary="An agent classifies a support message with an adaptive model choice, a router sends it to a queue, technical details are extracted in parallel, and an idempotent ticket is opened."
          shows={["agent", "approved tools", "model routing", "conditional branches", "durable ticket", "evaluation"]}
        >
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" onClick={triage} loading={busy === "triage"}><PlayCircle className="size-3.5" /> Run triage</Button>
            <span className="text-xs text-subtle">opens the run debugger; use <em>Run eval</em> there to score it</span>
          </div>
          <Recorded source={`${RECORDED.models.cheap} / ${RECORDED.models.strong} on Ollama`}>
            {t.completed}/{t.runs} runs completed; the classifier used {Object.entries(t.classifyModels).map(([m, n]) => `${m} ×${n}`).join(", ")}.
            Queue accuracy was {t.queueCorrect}/{t.runs} during the router&apos;s cold start (small synthetic sample).
            Unselected branches were skipped, not run. Source: <code className="font-mono">docs/workflows/support-incident-triage.md</code>.
          </Recorded>
        </DemoCard>

        <DemoCard
          letter="B" testId="demo-recovery" title="Distributed crash recovery" icon={<HeartPulse className="size-4" />}
          summary="A parallel runbook runs, its worker is killed with SIGKILL after the first checkpoint, the lease expires, and another worker resumes from the checkpoints. The ticket is created exactly once."
          shows={["parallel DAG", "lease fencing", "checkpoint reuse", "idempotent side effect", "replay and diff"]}
        >
          <Recorded source="mock provider, 1.5 s per model call">
            <ul className="flex flex-col gap-1">
              <li>Killed after <code className="font-mono">{r.completedBeforeKill.join(", ")}</code> had checkpointed; the run completed on attempt {r.attemptCount}, {r.secondsFromKillToDone} s after the kill.</li>
              <li>Step attempts: {Object.entries(r.nodeAttempts).map(([n, a]) => `${n} ×${a}`).join(", ")}. Only the in-flight step ran twice.</li>
              <li>Tickets: {r.tickets.length} ({r.tickets.map((x) => `${x[0]} ${x[1]}`).join(", ")}); trace markers {r.traceMarkers.join(", ")}; replay {r.replayStatus}.</li>
            </ul>
          </Recorded>
          <div className="flex flex-col gap-2">
            <span className="text-xs text-muted-foreground">
              Reproduce with <strong>isolated</strong> workers: the script starts its own API and workers on a private stream and kills only a worker it started.
            </span>
            <Command>{"cd apps/worker && .venv/bin/python demos/run_reference_workflows.py --only C"}</Command>
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="secondary" onClick={recovery} loading={busy === "recovery"}><PlayCircle className="size-3.5" /> Run the runbook (no crash)</Button>
              <span className="text-xs text-subtle">the UI never stops a shared worker</span>
            </div>
          </div>
        </DemoCard>

        <DemoCard
          letter="C" testId="demo-routing" title="Adaptive model routing" icon={<Split className="size-4" />}
          summary="Queue a batch of tasks and watch which model the router picks for each. The measured experiments, including where adaptive routing lost to always-strong, are on the Routing page."
          shows={["UCB", "exploration", "per-task choice", "measured quality and latency", "limitations"]}
        >
          <RoutingBatch />
        </DemoCard>

        <DemoCard
          letter="D" testId="demo-governance" title="Runtime governance" icon={<ShieldCheck className="size-4" />}
          summary="Budgets stop a run before a step would exceed them, cancellation aborts in-flight work, routers skip unselected branches, and uncertain side effects wait for a human."
          shows={["budget enforcement", "cancellation", "conditional execution", "reconciliation"]}
        >
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <Button size="sm" variant="secondary" onClick={budget} loading={busy === "budget"}><Coins className="size-3.5" /> Run with a $0.000001 budget</Button>
            <Button size="sm" variant="secondary" onClick={cancel} loading={busy === "cancel"}><Ban className="size-3.5" /> Start, then cancel</Button>
            <Button size="sm" variant="secondary" onClick={triage} loading={busy === "triage"}><GitBranch className="size-3.5" /> See skipped branches</Button>
            <Link to="/runs" className="inline-flex h-8 items-center justify-center gap-1.5 rounded-md border border-border px-3 text-xs text-muted-foreground hover:bg-surface-raised hover:text-foreground">
              <TicketCheck className="size-3.5" /> Reconciliation: find a run that needs it
            </Link>
          </div>
          <p className="text-xs leading-relaxed text-subtle">
            Reconciliation appears when a worker dies after a side-effecting tool may have run but before its receipt was recorded. The run then stops
            as <em>needs reconciliation</em> instead of retrying blindly, and the run page asks whether the effect happened. The browser suite produces
            one in <code className="font-mono">e2e/reconciliation.spec.ts</code>; see <code className="font-mono">docs/tool-idempotency.md</code>.
          </p>
        </DemoCard>
      </div>
    </div>
  );
}
