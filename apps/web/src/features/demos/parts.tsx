import { Disc, FlaskConical, PlayCircle, PlugZap, Terminal, type LucideIcon } from "lucide-react";
import { useCallback, useState, type ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError, cloneTemplate, listWorkflows } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { Workflow } from "@/types";

const DEMO_PREFIX = "Demo · ";

/** Reuse the demo copy of a template, or clone one. Never touches other workflows. */
export async function demoWorkflow(slug: string, name: string): Promise<Workflow> {
  const full = DEMO_PREFIX + name;
  const existing = (await listWorkflows()).find((w) => w.name === full);
  return existing ?? cloneTemplate(slug, { name: full, description: `Created by the Demos page from the ${slug} template.` });
}

export function useAction() {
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

/**
 * Where what a card shows comes from. Every demonstration carries at least
 * one of these, so a reader can tell a run happening now from a dated
 * recording, and real inputs from generated ones.
 */
export type Provenance = "live" | "recording" | "synthetic" | "emulator";

export const PROVENANCE: Record<Provenance, { label: string; icon: LucideIcon; meaning: string }> = {
  live: {
    label: "Live",
    icon: PlayCircle,
    meaning: "The button starts a real run on this deployment, with whatever models its workers are configured for.",
  },
  recording: {
    label: "Recording",
    icon: Disc,
    meaning: "Dated results of an earlier real run, generated from the result files in the repository. Nothing is re-run when you open the page.",
  },
  synthetic: {
    label: "Synthetic data",
    icon: FlaskConical,
    meaning: "Every invoice, screenshot, contract and call in the recordings was generated for testing. No customer data, and no sample media ships with the app.",
  },
  emulator: {
    label: "Emulator-tested",
    icon: PlugZap,
    meaning: "The OpenAI, Anthropic and Gemini adapters were tested against local emulators only. No request was sent to a paid provider.",
  },
};

/** Icon and word; never a colour of its own (colour stays with kind and state). */
export function ProvenanceTag({ kind, className }: { kind: Provenance; className?: string }) {
  const { label, icon: Icon, meaning } = PROVENANCE[kind];
  return (
    <span
      title={meaning}
      className={cn(
        "inline-flex items-center gap-1 whitespace-nowrap rounded-md border border-border bg-surface-raised px-1.5 py-px font-mono text-[10px] uppercase leading-4 tracking-[0.06em] text-muted-foreground",
        className,
      )}
    >
      <Icon className="size-3" aria-hidden="true" />
      {label}
    </span>
  );
}

export function ProvenanceLegend() {
  return (
    <section aria-labelledby="provenance-title" className="panel p-4" data-testid="demo-provenance">
      <h2 id="provenance-title" className="eyebrow mb-3">How to read this page</h2>
      <dl className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-2 xl:grid-cols-4">
        {(Object.keys(PROVENANCE) as Provenance[]).map((k) => (
          <div key={k} className="flex min-w-0 flex-col gap-1.5">
            <dt><ProvenanceTag kind={k} /></dt>
            <dd className="text-xs leading-relaxed text-muted-foreground">{PROVENANCE[k].meaning}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

export function DemoCard({ eyebrow, title, icon, summary, shows, provenance, children, testId }: {
  eyebrow: string; title: string; icon: ReactNode; summary: string; shows: string[]; provenance: Provenance[];
  children: ReactNode; testId: string;
}) {
  return (
    <Card className="flex min-w-0 flex-col" data-testid={testId}>
      <CardHeader>
        <div className="flex flex-wrap items-start gap-x-3 gap-y-2.5">
          <span className="flex size-9 shrink-0 items-center justify-center rounded-xl bg-violet/10 text-accent-foreground ring-1 ring-inset ring-violet/25">{icon}</span>
          <div className="min-w-0 flex-1">
            <span className="eyebrow">{eyebrow}</span>
            <CardTitle className="text-base">{title}</CardTitle>
          </div>
          {/* Beside the title when there is room, on a row of its own on a phone. */}
          <ul aria-label="Where this comes from" className="flex basis-full flex-wrap gap-1 sm:max-w-[45%] sm:basis-auto sm:justify-end">
            {provenance.map((p) => <li key={p}><ProvenanceTag kind={p} /></li>)}
          </ul>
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
export function Recorded({ source, date = "2026-12-01", children }: { source: string; date?: string; children: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-border bg-surface-sunken p-3 text-xs leading-relaxed text-muted-foreground">
      <span className="eyebrow mb-1.5 block">Recorded {date} · {source}</span>
      {children}
    </div>
  );
}

export function Command({ children }: { children: string }) {
  return (
    <pre tabIndex={0} className="overflow-x-auto rounded-lg border border-border bg-surface-sunken px-3 py-2 font-mono text-2xs text-muted-foreground"><Terminal className="mr-1.5 inline size-3 text-subtle" />{children}</pre>
  );
}
