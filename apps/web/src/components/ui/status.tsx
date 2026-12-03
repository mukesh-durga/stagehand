import { AlertTriangle, Ban, Check, CircleDashed, LifeBuoy, Minus, RotateCcw, X } from "lucide-react";

import { cn } from "@/lib/utils";

/**
 * Every execution state the runtime can report, with one visual language used
 * by the canvas, timelines, tables and the landing page (Phase 29).
 * Running and retrying states pulse; reduced motion keeps the colour only.
 */
export type ExecState =
  | "waiting" | "queued" | "running" | "completed" | "failed" | "retrying" | "skipped"
  | "recovered" | "cancelled" | "reconciliation" | "budget_exceeded" | "dead_lettered" | "idle";

interface Tone { label: string; dot: string; text: string; ring: string; bg: string; pulse?: boolean; hsl: string }

export const STATE_TONES: Record<ExecState, Tone> = {
  idle: { label: "Idle", dot: "bg-subtle", text: "text-muted-foreground", ring: "ring-border", bg: "bg-surface-raised", hsl: "var(--subtle)" },
  waiting: { label: "Waiting", dot: "bg-subtle", text: "text-muted-foreground", ring: "ring-border", bg: "bg-surface-raised", hsl: "var(--subtle)" },
  queued: { label: "Queued", dot: "bg-info", text: "text-info", ring: "ring-info/25", bg: "bg-info/10", hsl: "var(--info)" },
  running: { label: "Running", dot: "bg-violet", text: "text-accent-foreground", ring: "ring-violet/30", bg: "bg-violet/12", pulse: true, hsl: "var(--violet)" },
  retrying: { label: "Retrying", dot: "bg-warning", text: "text-warning", ring: "ring-warning/30", bg: "bg-warning/10", pulse: true, hsl: "var(--warning)" },
  completed: { label: "Completed", dot: "bg-success", text: "text-success", ring: "ring-success/25", bg: "bg-success/10", hsl: "var(--success)" },
  recovered: { label: "Recovered", dot: "bg-cyan", text: "text-cyan", ring: "ring-cyan/30", bg: "bg-cyan/10", hsl: "var(--cyan)" },
  failed: { label: "Failed", dot: "bg-destructive", text: "text-destructive", ring: "ring-destructive/30", bg: "bg-destructive/10", hsl: "var(--destructive)" },
  dead_lettered: { label: "Dead-lettered", dot: "bg-destructive", text: "text-destructive", ring: "ring-destructive/30", bg: "bg-destructive/10", hsl: "var(--destructive)" },
  skipped: { label: "Skipped", dot: "bg-border-strong", text: "text-subtle", ring: "ring-border", bg: "bg-transparent", hsl: "var(--border-strong)" },
  cancelled: { label: "Cancelled", dot: "bg-muted-foreground", text: "text-muted-foreground", ring: "ring-border-strong", bg: "bg-surface-raised", hsl: "var(--muted-foreground)" },
  reconciliation: { label: "Needs reconciliation", dot: "bg-warning", text: "text-warning", ring: "ring-warning/30", bg: "bg-warning/10", hsl: "var(--warning)" },
  budget_exceeded: { label: "Budget exceeded", dot: "bg-warning", text: "text-warning", ring: "ring-warning/30", bg: "bg-warning/10", hsl: "var(--warning)" },
};

/** Map a backend status string (run or node) to a visual state. */
export function toExecState(status: string | null | undefined): ExecState {
  switch (status) {
    case "pending": case "waiting": return "waiting";
    case "queued": return "queued";
    case "running": case "started": return "running";
    case "completed": case "succeeded": case "success": return "completed";
    case "failed": case "error": case "timed_out": return "failed";
    case "retrying": case "retry_scheduled": return "retrying";
    case "skipped": return "skipped";
    case "recovered": return "recovered";
    case "cancelled": case "canceled": return "cancelled";
    case "needs_reconciliation": case "reconciliation_required": return "reconciliation";
    case "budget_exceeded": return "budget_exceeded";
    case "dead_lettered": return "dead_lettered";
    default: return "idle";
  }
}

export function StatusDot({ state, className }: { state: ExecState; className?: string }) {
  const t = STATE_TONES[state];
  return (
    <span
      aria-hidden="true"
      style={{ ["--pulse-color" as string]: t.hsl }}
      className={cn("inline-block size-2 shrink-0 rounded-full", t.dot, t.pulse && "animate-pulse-ring", className)}
    />
  );
}

export function StatusPill({ state, label, className }: { state: ExecState; label?: string; className?: string }) {
  const t = STATE_TONES[state];
  return (
    <span
      data-state={state}
      className={cn(
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset",
        t.bg, t.text, t.ring, className,
      )}
    >
      <StatusDot state={state} />
      {label ?? t.label}
    </span>
  );
}

/**
 * A status mark with a shape per state, so state never rests on colour
 * alone: a ring that fills as work progresses, a check, a cross, a dash.
 */
export function StatusGlyph({ state, className }: { state: ExecState; className?: string }) {
  const t = STATE_TONES[state];
  const box = cn("inline-flex size-4 shrink-0 items-center justify-center rounded-full", className);
  const icon = "size-2.5";
  switch (state) {
    case "completed":
      return <span aria-hidden="true" className={cn(box, "bg-success/20 text-success")}><Check className={icon} strokeWidth={3.5} /></span>;
    case "recovered":
      return <span aria-hidden="true" className={cn(box, "bg-cyan/20 text-cyan")}><LifeBuoy className={icon} strokeWidth={3} /></span>;
    case "failed": case "dead_lettered":
      return <span aria-hidden="true" className={cn(box, "bg-destructive/20 text-destructive")}><X className={icon} strokeWidth={3.5} /></span>;
    case "retrying":
      return <span aria-hidden="true" className={cn(box, "bg-warning/20 text-warning")}><RotateCcw className={cn(icon, "motion-safe:animate-spin-slow")} strokeWidth={3} /></span>;
    case "reconciliation": case "budget_exceeded":
      return <span aria-hidden="true" className={cn(box, "bg-warning/20 text-warning")}><AlertTriangle className={icon} strokeWidth={3} /></span>;
    case "cancelled":
      return <span aria-hidden="true" className={cn(box, "bg-surface-overlay text-muted-foreground")}><Ban className={icon} strokeWidth={3} /></span>;
    case "skipped":
      return <span aria-hidden="true" className={cn(box, "text-subtle")}><Minus className={icon} strokeWidth={3} /></span>;
    case "running":
      return (
        <span aria-hidden="true" style={{ ["--pulse-color" as string]: t.hsl }} className={cn(box, "border-2 border-violet motion-safe:animate-pulse-ring")}>
          <span className="size-1.5 rounded-full bg-violet" />
        </span>
      );
    case "queued":
      return <span aria-hidden="true" className={cn(box, "text-info")}><CircleDashed className="size-4" strokeWidth={2} /></span>;
    default:
      return <span aria-hidden="true" className={cn(box, "border-2 border-border-strong")} />;
  }
}
