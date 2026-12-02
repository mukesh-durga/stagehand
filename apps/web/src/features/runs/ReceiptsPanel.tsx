import { AlertTriangle, CheckCircle2, Loader2, Play, XCircle } from "lucide-react";
import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import { listTools, resolveToolReceipt, resumeRun } from "@/lib/api";
import type { ToolCatalogEntry, ToolReceipt, WorkflowRun } from "@/types";

const BLANK: Record<string, unknown> = { string: "", number: 0, integer: 0, boolean: false, array: [], object: {} };

/**
 * A starting point for "what the target system shows": the tool's required
 * output fields, pre-filled from the call's input where the names match.
 * The operator replaces the rest with what they observed.
 */
export function observedResultTemplate(
  outputSchema: Record<string, unknown> | undefined,
  input: Record<string, unknown>,
): Record<string, unknown> {
  const props = (outputSchema?.properties ?? {}) as Record<string, { type?: string }>;
  const required = Array.isArray(outputSchema?.required) ? (outputSchema!.required as string[]) : [];
  return Object.fromEntries(
    required.map((k) => [k, k in input ? input[k] : BLANK[props[k]?.type ?? "string"] ?? ""]),
  );
}

function stateVariant(r: ToolReceipt) {
  if (r.reconciliation_state === "required") return "destructive" as const;
  if (r.state === "succeeded") return "success" as const;
  if (r.state === "failed") return "muted" as const;
  return "default" as const;
}

/**
 * Side-effect receipts for the run. When an outcome is unknown, the operator
 * checks the target system and records what actually happened; the run then
 * resumes without repeating confirmed effects.
 */
export function ReceiptsPanel({
  run,
  receipts,
  onChanged,
}: {
  run: WorkflowRun;
  receipts: ToolReceipt[];
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null); // receipt whose result is being recorded
  const [draft, setDraft] = useState("");
  const [catalog, setCatalog] = useState<ToolCatalogEntry[]>([]);
  const needsInput = receipts.some((r) => r.reconciliation_state === "required");
  useEffect(() => {
    if (needsInput && catalog.length === 0) void listTools().then(setCatalog).catch(() => undefined);
  }, [needsInput, catalog.length]);
  if (receipts.length === 0) return null;

  const startHappened = (r: ToolReceipt) => {
    const schema = catalog.find((t) => t.name === r.tool_name)?.output_schema;
    const input = r.input && typeof r.input === "object" ? (r.input as Record<string, unknown>) : {};
    setDraft(JSON.stringify(observedResultTemplate(schema, input), null, 2));
    setEditing(r.id);
    setError(null);
  };

  const recordHappened = (r: ToolReceipt) => {
    let result: Record<string, unknown>;
    try {
      result = JSON.parse(draft) as Record<string, unknown>;
    } catch {
      setError("The observed result must be valid JSON.");
      return;
    }
    void act(`${r.id}:s`, async () => {
      await resolveToolReceipt(run.id, r.id, { outcome: "succeeded", result, note: "confirmed in target system" });
      setEditing(null);
    });
  };

  const unresolved = receipts.filter((r) => r.reconciliation_state === "required");
  const canResume = run.status === "needs_reconciliation" && unresolved.length === 0;

  async function act(key: string, fn: () => Promise<unknown>) {
    setBusy(key);
    setError(null);
    try {
      await fn();
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Request failed");
    } finally {
      setBusy(null);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          Side-effect receipts
          {unresolved.length > 0 && (
            <Badge variant="destructive">
              <AlertTriangle className="mr-1 h-3 w-3" />
              {unresolved.length} need reconciliation
            </Badge>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        {run.status === "needs_reconciliation" && (
          <p className="text-xs text-muted-foreground">
            The run paused because a side effect's outcome is unknown. Check the target system,
            record what happened, then resume. Confirmed effects are not repeated.
          </p>
        )}
        {error && <div className="text-xs text-destructive">{error}</div>}
        <ul className="flex flex-col gap-2">
          {receipts.map((r) => (
            <li key={r.id} className="rounded-md border border-border p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs">{r.node_id}</span>
                <span className="text-xs text-amber-400">{r.tool_name}</span>
                <Badge variant={stateVariant(r)}>
                  {r.reconciliation_state === "required" ? "outcome unknown" : r.state}
                </Badge>
                {r.resolution && (
                  <span className="text-xs text-muted-foreground">
                    resolved as {r.resolution} by {r.resolved_by}
                  </span>
                )}
                <span className="ml-auto font-mono text-[10px] text-muted-foreground">
                  {r.idempotency_key}
                </span>
              </div>
              {r.error_message && (
                <div className="mt-1 text-xs text-muted-foreground">{r.error_message}</div>
              )}
              <div className="mt-1 text-xs text-muted-foreground">
                attempts: {r.attempts.map((a) => String(a.status)).join(" → ") || "—"}
              </div>
              {r.reconciliation_state === "required" && (
                <div className="mt-2 flex gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy !== null || editing === r.id}
                    onClick={() => startHappened(r)}
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    It happened
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy !== null}
                    onClick={() =>
                      void act(`${r.id}:f`, () =>
                        resolveToolReceipt(run.id, r.id, {
                          outcome: "failed",
                          note: "not found in target system",
                        }),
                      )
                    }
                  >
                    {busy === `${r.id}:f` ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <XCircle className="h-3.5 w-3.5" />
                    )}
                    It did not happen
                  </Button>
                </div>
              )}
              {r.reconciliation_state === "required" && editing === r.id && (
                <div className="mt-2 flex flex-col gap-2">
                  <label className="flex flex-col gap-1 text-xs text-muted-foreground">
                    Result observed in the target system (JSON, as the tool would have returned it)
                    <Textarea
                      className="min-h-24 font-mono text-xs"
                      value={draft}
                      onChange={(e) => setDraft(e.target.value)}
                    />
                  </label>
                  <div className="flex gap-2">
                    <Button size="sm" disabled={busy !== null} onClick={() => recordHappened(r)}>
                      {busy === `${r.id}:s` ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <CheckCircle2 className="h-3.5 w-3.5" />
                      )}
                      Record as happened
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>
                      Cancel
                    </Button>
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
        {canResume && (
          <Button
            size="sm"
            className="w-fit"
            disabled={busy !== null}
            onClick={() => void act("resume", () => resumeRun(run.id))}
          >
            {busy === "resume" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Play className="h-3.5 w-3.5" />
            )}
            Resume run
          </Button>
        )}
      </CardContent>
    </Card>
  );
}
