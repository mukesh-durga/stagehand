import { Badge } from "@/components/ui/badge";

export function RunStatusBadge({ status }: { status: string }) {
  const variant =
    status === "completed"
      ? "success"
      : status === "failed" || status === "dead_lettered"
        ? "destructive"
        : status === "running" || status === "queued"
          ? "default"
          : "muted";
  const label = status === "needs_reconciliation" ? "needs reconciliation" : status.replace("_", " ");
  return <Badge variant={variant}>{label}</Badge>;
}
