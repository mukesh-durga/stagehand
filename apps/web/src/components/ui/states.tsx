import { AlertTriangle, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** First-use and no-results states: say what is missing and how to fix it. */
export function EmptyState({ icon, title, description, action, className }: {
  icon?: ReactNode; title: string; description?: ReactNode; action?: ReactNode; className?: string;
}) {
  return (
    <div className={cn("flex flex-col items-center justify-center gap-3 rounded-xl border border-dashed border-border px-6 py-12 text-center", className)}>
      {icon && (
        <div className="flex size-11 items-center justify-center rounded-xl border border-border bg-surface-raised text-accent-foreground shadow-e1 [&_svg]:size-5">
          {icon}
        </div>
      )}
      <div className="flex max-w-sm flex-col gap-1">
        <h3 className="text-md font-medium">{title}</h3>
        {description && <p className="text-sm text-muted-foreground">{description}</p>}
      </div>
      {action}
    </div>
  );
}

/** A failure the user can act on: what happened, and retry when possible. */
export function ErrorState({ title = "Something went wrong", message, onRetry, className }: {
  title?: string; message?: string | null; onRetry?: () => void; className?: string;
}) {
  return (
    <div role="alert" className={cn("flex items-start gap-3 rounded-xl border border-destructive/30 bg-destructive/[0.06] p-4", className)}>
      <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden="true" />
      <div className="flex flex-1 flex-col gap-1">
        <p className="text-sm font-medium text-foreground">{title}</p>
        {message && <p className="text-sm text-muted-foreground">{message}</p>}
      </div>
      {onRetry && (
        <Button size="sm" variant="secondary" onClick={onRetry}>
          <RefreshCw /> Retry
        </Button>
      )}
    </div>
  );
}

/** Small label + value pair used in stat rows. */
export function Stat({ label, value, hint, className, tone }: {
  label: string; value: ReactNode; hint?: ReactNode; className?: string; tone?: "default" | "success" | "warning" | "destructive" | "violet";
}) {
  const toneClass = { default: "", success: "text-success", warning: "text-warning", destructive: "text-destructive", violet: "text-accent-foreground" }[tone ?? "default"];
  return (
    <div className={cn("flex flex-col gap-1", className)}>
      <span className="eyebrow">{label}</span>
      <span className={cn("font-mono text-xl font-medium tabular-nums tracking-tight", toneClass)}>{value}</span>
      {hint && <span className="text-xs text-subtle">{hint}</span>}
    </div>
  );
}
