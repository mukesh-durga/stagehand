import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import type { WorkflowRun } from "@/types";

const REASON_LABEL: Record<string, string> = {
  completed: "Completed normally",
  budget_exceeded: "Stopped: budget exhausted",
  max_steps_exceeded: "Stopped: step limit reached",
  max_runtime_exceeded: "Stopped: runtime limit reached",
  node_failed: "Stopped: a step failed",
  validation_failed: "Stopped: workflow failed validation",
  cancelled: "Cancelled",
  error: "Stopped: unexpected error",
};

const SOURCE_LABEL: Record<string, string> = {
  simulated: "simulated (mock prices, no spend)",
  price_table: "estimated from provider token usage",
  price_table_unknown_model: "estimated at highest known price",
  local_compute: "local inference ($0 API cost)",
  estimated_conservative: "worst case charged (usage unknown)",
};

function Bar({ ratio }: { ratio: number }) {
  const pct = Math.min(100, Math.max(0, ratio * 100));
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-secondary" aria-hidden>
      <div
        className={cn(
          "h-full rounded-full",
          pct >= 100 ? "bg-destructive" : pct >= 80 ? "bg-amber-500" : "bg-emerald-500",
        )}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}

const usd = (v: number | null | undefined) => (v == null ? "∞" : `$${v.toFixed(6)}`);

/** Budget utilization, remaining headroom, cost provenance and termination reason. */
export function BudgetPanel({ run }: { run: WorkflowRun }) {
  const b = run.budget;
  const reason = run.termination_reason;
  if (!b && !reason) return null;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Budget</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        {reason && (
          <div
            className={cn(
              "w-fit rounded-md px-2 py-1 text-xs font-medium",
              reason === "completed"
                ? "bg-emerald-500/10 text-emerald-500"
                : "bg-destructive/10 text-destructive",
            )}
          >
            {REASON_LABEL[reason] ?? reason}
          </div>
        )}
        {b && (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <div className="flex flex-col gap-1">
              <div className="flex justify-between text-xs text-muted-foreground">
                <span>Cost</span>
                <span>
                  {usd(b.consumed_usd)} of {usd(b.limit_usd)}
                </span>
              </div>
              {b.limit_usd != null && b.limit_usd > 0 && (
                <Bar ratio={b.consumed_usd / b.limit_usd} />
              )}
              <span className="text-xs text-muted-foreground">
                Remaining {usd(b.remaining_usd)}
                {b.reserved_usd > 0 && ` · ${usd(b.reserved_usd)} reserved in flight`}
                {b.overrun_usd > 0 && ` · overrun ${usd(b.overrun_usd)}`}
              </span>
            </div>
            <div className="flex flex-col gap-1">
              <div className="flex justify-between text-xs text-muted-foreground">
                <span>Tokens</span>
                <span>
                  {b.consumed_tokens.toLocaleString()} of{" "}
                  {b.limit_tokens == null ? "∞" : b.limit_tokens.toLocaleString()}
                </span>
              </div>
              {b.limit_tokens != null && b.limit_tokens > 0 && (
                <Bar ratio={b.consumed_tokens / b.limit_tokens} />
              )}
            </div>
          </div>
        )}
        {b && b.cost_sources.length > 0 && (
          <span className="text-xs text-muted-foreground">
            Cost basis: {b.cost_sources.map((s) => SOURCE_LABEL[s] ?? s).join("; ")}
          </span>
        )}
      </CardContent>
    </Card>
  );
}
