import { Activity, Cpu, LifeBuoy } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { Logo } from "@/components/brand/Logo";
import { WorkflowThumb } from "@/features/workflows/WorkflowThumb";
import type { WorkflowGraph } from "@/types";

/** An example graph for the picture beside the form (not a user's workflow). */
const SAMPLE: WorkflowGraph = {
  nodes: [
    { id: "in", type: "input", position: { x: 0, y: 100 }, config: {} },
    { id: "classify", type: "agent", position: { x: 180, y: 100 }, config: {} },
    { id: "route", type: "router", position: { x: 360, y: 100 }, config: {} },
    { id: "triage", type: "agent", position: { x: 540, y: 20 }, config: {} },
    { id: "search", type: "tool", position: { x: 720, y: 20 }, config: {} },
    { id: "reply", type: "agent", position: { x: 540, y: 180 }, config: {} },
    { id: "out", type: "output", position: { x: 900, y: 100 }, config: {} },
  ],
  edges: [
    { id: "e1", source: "in", target: "classify" }, { id: "e2", source: "classify", target: "route" },
    { id: "e3", source: "route", target: "triage" }, { id: "e4", source: "route", target: "reply" },
    { id: "e5", source: "triage", target: "search" }, { id: "e6", source: "search", target: "out" },
    { id: "e7", source: "reply", target: "out" },
  ],
} as WorkflowGraph;

const POINTS = [
  { icon: LifeBuoy, title: "Durable by construction", body: "Leases, fencing tokens and checkpoints: a run survives the worker that started it." },
  { icon: Activity, title: "Every step is traced", body: "Model calls, tool calls, routing and recovery stream live and can be replayed." },
  { icon: Cpu, title: "Local models, no bill", body: "Runs on Ollama, Postgres, Redis and ClickHouse on your own machine." },
];

/** Shared frame for sign in / sign up: the form on the left, what the product is on the right. */
export function AuthShell({ title, subtitle, children, footer }: { title: string; subtitle?: string; children: ReactNode; footer: ReactNode }) {
  return (
    <div className="relative grid min-h-screen overflow-hidden bg-background lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <div className="relative flex items-center justify-center px-4 py-12">
        <div aria-hidden="true" className="pointer-events-none absolute -top-48 left-1/2 h-[30rem] w-[40rem] -translate-x-1/2 rounded-full bg-violet/15 blur-[110px]" />
        <div className="relative z-10 w-full max-w-sm animate-fade-up">
          <Link to="/" aria-label="Stagehand home" className="mb-8 flex justify-center"><Logo /></Link>
          <div className="panel-glass p-6 !rounded-2xl">
            <h1 className="text-center text-xl font-semibold tracking-tight">{title}</h1>
            {subtitle && <p className="mt-1 text-center text-sm text-muted-foreground">{subtitle}</p>}
            {children}
            <p className="mt-5 text-center text-sm text-muted-foreground">{footer}</p>
          </div>
          <p className="mt-6 text-center text-xs text-subtle">Local accounts only. Nothing is emailed; no payment details are collected.</p>
        </div>
      </div>

      <aside aria-label="About Stagehand" className="relative hidden overflow-hidden border-l border-border bg-surface-sunken lg:flex lg:flex-col lg:justify-center">
        <div aria-hidden="true" className="pointer-events-none absolute inset-0 bg-grid-lg [mask-image:radial-gradient(ellipse_at_center,black,transparent_78%)]" />
        <div aria-hidden="true" className="prism !top-auto bottom-[-260px] opacity-60" />
        <div className="relative mx-auto flex w-full max-w-xl flex-col gap-8 px-12">
          <div className="flex flex-col gap-3">
            <span className="index-label"><b>Stagehand</b><span aria-hidden="true">/</span>agent runtime</span>
            <p className="text-balance text-3xl font-semibold leading-[1.1] tracking-[-0.035em]">
              Build, execute, observe and recover <span className="text-gradient">intelligent workflows.</span>
            </p>
          </div>
          <div className="overflow-hidden rounded-2xl border border-white/[0.08] shadow-e3">
            <WorkflowThumb graph={SAMPLE} className="h-44 w-full" />
          </div>
          <ul className="flex flex-col gap-4">
            {POINTS.map((p) => (
              <li key={p.title} className="flex items-start gap-3">
                <span className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg border border-border bg-surface-raised text-accent-foreground shadow-e1">
                  <p.icon className="size-4" aria-hidden="true" />
                </span>
                <span className="flex flex-col">
                  <span className="text-sm font-medium text-foreground">{p.title}</span>
                  <span className="text-sm leading-relaxed text-muted-foreground">{p.body}</span>
                </span>
              </li>
            ))}
          </ul>
        </div>
      </aside>
    </div>
  );
}
