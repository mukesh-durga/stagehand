import { HeartPulse, History, RotateCcw, ShieldAlert, Unplug } from "lucide-react";
import { memo, useMemo } from "react";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { timestampMicros } from "@/lib/runTrace";
import { cn } from "@/lib/utils";
import type { TraceEvent } from "@/types";

type Meta = Record<string, unknown>;
const list = (v: unknown) => (Array.isArray(v) ? v.map(String) : []);
const worker = (v: unknown) => (typeof v === "string" && v ? v.split(":").slice(-1)[0] : null);

const KINDS: Record<string, { icon: typeof History; tone: string; text: (e: TraceEvent, m: Meta) => string }> = {
  lease_lost: {
    icon: Unplug, tone: "text-warning",
    text: (_e, m) => `Worker ${worker(m.worker_id) ?? "?"} lost its lease and stopped writing (fenced).`,
  },
  run_recovered: {
    icon: HeartPulse, tone: "text-cyan",
    text: (_e, m) => {
      const done = list(m.completed_checkpoints);
      return `Attempt ${m.attempt ?? "?"} took over${worker(m.worker_id) ? ` on worker ${worker(m.worker_id)}` : ""}`
        + (done.length ? `, keeping ${done.length} finished step${done.length === 1 ? "" : "s"}.` : "; nothing had finished yet.");
    },
  },
  checkpoint_reused: {
    icon: History, tone: "text-cyan",
    text: (e) => `${e.node_id}: reused its stored checkpoint instead of running again.`,
  },
  agent_resumed: {
    icon: RotateCcw, tone: "text-cyan",
    text: (e, m) => `${e.node_id}: agent loop resumed at step ${m.iteration ?? m.step ?? "?"} from its saved transcript.`,
  },
  tool_reconciliation_required: {
    icon: ShieldAlert, tone: "text-warning",
    text: (e) => `${e.node_id}: ${e.tool_name || "a tool"} may have run before the crash. Its outcome needs reconciling, so it is not retried blindly.`,
  },
};

/**
 * Durability story: how a failed worker was replaced, which checkpoints were
 * reused, and which side effects need a human decision. Hidden when the run
 * had no such events.
 */
export const RecoveryTimeline = memo(function RecoveryTimeline({ events, runStart, onSelectEvent }: {
  events: readonly TraceEvent[]; runStart: number | null; onSelectEvent: (e: TraceEvent) => void;
}) {
  const items = useMemo(() => events.filter((e) => e.event_type in KINDS).slice(0, 200), [events]);
  if (items.length === 0) return null;
  return (
    <Card data-testid="recovery-timeline">
      <CardHeader>
        <CardTitle>Recovery and durability</CardTitle>
        <CardDescription>Lease loss, takeover, reused checkpoints and uncertain side effects, in order.</CardDescription>
      </CardHeader>
      <CardContent>
        <ol className="relative flex flex-col gap-3 border-l border-border pl-5">
          {items.map((e) => {
            const k = KINDS[e.event_type];
            const Icon = k.icon;
            return (
              <li key={e.event_id} className="relative animate-event-in">
                <span className={cn("absolute -left-[31px] top-0 flex size-5 items-center justify-center rounded-full bg-surface ring-1 ring-border", k.tone)}>
                  <Icon className="size-3" aria-hidden="true" />
                </span>
                <button type="button" onClick={() => onSelectEvent(e)} className="text-left text-sm text-foreground hover:underline">
                  {k.text(e, e.metadata_json ?? {})}
                </button>
                {runStart != null && (
                  <span className="ml-2 font-mono text-2xs text-subtle">+{((timestampMicros(e.timestamp) - runStart) / 1e6).toFixed(2)}s</span>
                )}
              </li>
            );
          })}
        </ol>
      </CardContent>
    </Card>
  );
});
