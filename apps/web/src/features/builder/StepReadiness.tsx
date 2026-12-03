import { AlertTriangle, Check } from "lucide-react";

import { useCapabilities } from "@/hooks/useCapabilities";
import type { WorkflowNodeConfig, WorkflowNodeType } from "@/types";

import { stepRequirements } from "./mediaGraph";

/**
 * Whether the hosted models and processors can do what this step needs,
 * from recorded capability probes (GET /models/capabilities). A capability
 * counts only when verified and available: the worker refuses the step
 * rather than falling back to a model that cannot read the file.
 */
export function StepReadiness({ type, config }: { type: WorkflowNodeType; config: WorkflowNodeConfig }) {
  const caps = useCapabilities();
  const reqs = stepRequirements(type, config);
  if (!caps || reqs.length === 0) return null;
  if (caps.workers_reporting === 0) {
    return (
      <p role="status" className="flex items-start gap-2 rounded-lg border border-border bg-surface-sunken px-2.5 py-2 text-2xs leading-relaxed text-muted-foreground">
        <AlertTriangle className="mt-px size-3.5 shrink-0 text-warning" aria-hidden="true" />
        No worker is reporting capabilities right now, so this step cannot be checked. Runs queue until a worker starts.
      </p>
    );
  }
  const rows = reqs.map((r) => ({
    ...r,
    by: caps.models.filter((m) => m.available && m.capabilities[r.capability] === "verified").map((m) => m.model),
  }));
  const missing = rows.filter((r) => r.by.length === 0);
  return (
    <div data-testid="step-readiness" className="flex flex-col gap-1.5 rounded-lg border border-border bg-surface-sunken px-2.5 py-2">
      <span className="flex items-center justify-between gap-2">
        <span className="whitespace-nowrap font-mono text-[9.5px] uppercase tracking-[0.12em] text-subtle">capability check</span>
        <span className={`whitespace-nowrap text-2xs ${missing.length ? "text-warning" : "text-success"}`}>{missing.length ? `${missing.length} missing` : "ready on hosted models"}</span>
      </span>
      <ul className="flex flex-col gap-1">
        {rows.map((r) => (
          <li key={r.capability} className="flex items-start gap-1.5 text-2xs leading-snug">
            {r.by.length > 0
              ? <Check className="mt-px size-3 shrink-0 text-success" aria-hidden="true" />
              : <AlertTriangle className="mt-px size-3 shrink-0 text-warning" aria-hidden="true" />}
            <span className="min-w-0">
              <span className="text-foreground">{r.label}</span>{" "}
              {r.by.length > 0
                ? <span className="break-all font-mono text-subtle">{r.by.slice(0, 2).join(", ")}{r.by.length > 2 ? ` +${r.by.length - 2}` : ""}</span>
                : <span className="text-warning">not verified on any hosted model or processor</span>}
            </span>
          </li>
        ))}
      </ul>
      {missing.length > 0 && (
        <span className="text-2xs leading-snug text-muted-foreground">
          The step will stop with an error instead of guessing. Use a provider key whose model passed a probe, or self-host with a model that does.
        </span>
      )}
    </div>
  );
}
