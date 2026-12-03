import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import type { NodeExecution, WorkflowRun } from "@/types";

function statusVariant(status: string) {
  if (status === "completed") return "success" as const;
  if (status === "failed") return "destructive" as const;
  if (status === "running") return "default" as const;
  return "muted" as const;
}

const shortWorker = (id: string | null | undefined) =>
  id ? id.split(":").slice(-1)[0] : "—";

/**
 * Durable step checkpoints: which worker ran each step, under which fencing
 * token, how many attempts it took, and whether a recovery reused it.
 */
export function CheckpointsPanel({
  run,
  nodes,
}: {
  run: WorkflowRun;
  nodes: NodeExecution[];
}) {
  if (nodes.length === 0) return null;
  const attempts = run.attempt_count ?? 0;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          Step checkpoints
          {run.recovered && (
            <Badge variant="muted">recovered · {attempts} run attempts</Badge>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Checkpoints">
          <table className="w-full text-left text-xs">
            <thead className="text-muted-foreground">
              <tr>
                <th className="py-1 pr-3 font-medium">Step</th>
                <th className="py-1 pr-3 font-medium">Status</th>
                <th className="py-1 pr-3 font-medium">Attempts</th>
                <th className="py-1 pr-3 font-medium">Worker</th>
                <th className="py-1 pr-3 font-medium">Token</th>
                <th className="py-1 pr-3 font-medium">Tokens in/out</th>
                <th className="py-1 pr-3 font-medium">Latency</th>
              </tr>
            </thead>
            <tbody className="font-mono">
              {nodes.map((n) => (
                <tr key={n.node_id} className="border-t border-border align-top">
                  <td className="py-1 pr-3">
                    {n.node_id} <span className="text-muted-foreground">({n.node_type})</span>
                  </td>
                  <td className="py-1 pr-3">
                    <Badge variant={statusVariant(n.status)}>{n.status}</Badge>
                  </td>
                  <td className="py-1 pr-3" title={n.attempts.map((a) => a.status).join(" → ")}>
                    {n.attempt_count}
                    {n.attempts.some((a) => a.status === "interrupted") && (
                      <span className="ml-1 text-warning">(interrupted)</span>
                    )}
                  </td>
                  <td className="py-1 pr-3">{shortWorker(n.worker_id)}</td>
                  <td className="py-1 pr-3">{n.fencing_token}</td>
                  <td className="py-1 pr-3">
                    {n.input_tokens}/{n.output_tokens}
                  </td>
                  <td className="py-1 pr-3">{n.latency_ms != null ? `${n.latency_ms}ms` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </CardContent>
    </Card>
  );
}
