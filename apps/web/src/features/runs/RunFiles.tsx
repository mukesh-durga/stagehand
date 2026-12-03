import { ArrowRight, Paperclip } from "lucide-react";
import { Link } from "react-router-dom";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { acceptKind, DATA_KIND, KindChip, type DataKind } from "@/features/media/modality";
import type { NodeStates } from "@/lib/runTrace";
import type { Artifact, WorkflowRun } from "@/types";

import { ArtifactThumb } from "../files/ArtifactPreview";

export interface RunFile {
  /** The name the run gave the file (input.artifacts.<name>), when it was attached by name. */
  name: string | null;
  id: string;
  filename: string;
  kind: string;
  /** Steps that loaded it (artifact_loaded), with what each produced from it. */
  readers: { nodeId: string; note?: string }[];
}

/**
 * The files a run read, joined from two sources: the names in the run's
 * input, and the artifact_loaded events of the steps that opened them. A
 * file named in the input but never loaded is listed with no reader.
 */
export function runFiles(run: Pick<WorkflowRun, "input">, states: NodeStates): RunFile[] {
  const named = (run.input as { artifacts?: unknown } | null)?.artifacts;
  const byId = new Map<string, RunFile>();
  if (named && typeof named === "object" && !Array.isArray(named)) {
    for (const [name, id] of Object.entries(named as Record<string, unknown>)) {
      if (typeof id === "string") byId.set(id, { name, id, filename: name, kind: "", readers: [] });
    }
  }
  for (const s of Object.values(states)) {
    for (const f of s.media?.files ?? []) {
      const cur = byId.get(f.id) ?? { name: null, id: f.id, filename: f.name, kind: f.kind, readers: [] };
      cur.filename = f.name;
      cur.kind = f.kind;
      cur.readers.push({ nodeId: s.nodeId, note: s.media?.note });
      byId.set(f.id, cur);
    }
  }
  return [...byId.values()];
}

const thumb = (f: RunFile): Artifact => ({
  id: f.id, filename: f.filename, kind: f.kind === "pdf" ? "document" : ((f.kind || "text") as Artifact["kind"]),
  media_type: f.kind === "pdf" ? "application/pdf" : "", size_bytes: 0, sha256: "", status: "ready",
  metadata: {}, source: null, parent_id: null, created_at: null, expires_at: null,
});

/** What each media step turns a file into, by node type. */
const PRODUCES: Record<string, DataKind> = { vision: "text", document: "fields", transcribe: "transcript", retrieve: "passages" };

/**
 * "Files in this run": each uploaded file, the steps that read it and what
 * they made of it. The modality path of a run in one place.
 */
export function RunFilesCard({ run, states, nodeTypes, onSelectNode }: {
  run: WorkflowRun; states: NodeStates; nodeTypes: ReadonlyMap<string, string>; onSelectNode: (id: string) => void;
}) {
  const files = runFiles(run, states);
  if (files.length === 0) return null;
  return (
    <Card data-testid="run-files">
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle className="flex items-center gap-2"><Paperclip className="size-3.5" aria-hidden="true" /> Files in this run ({files.length})</CardTitle>
        <span className="text-2xs text-subtle">
          Passed by id and checksum. Content reaches models as data and never enters the trace.{" "}
          <Link to="/files" className="underline underline-offset-2 hover:text-foreground">Your files</Link>
        </span>
      </CardHeader>
      <CardContent>
        <ul className="kind-media grid gap-2 lg:grid-cols-2">
          {files.map((f) => (
            <li key={f.id} className="flex min-w-0 items-center gap-3 rounded-xl border border-border bg-surface-sunken/60 p-2">
              <ArtifactThumb artifact={thumb(f)} className="size-14 shrink-0" />
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
                  <span className="truncate text-sm font-medium text-foreground" title={f.filename}>{f.filename}</span>
                  {f.kind && <KindChip kind={acceptKind(f.kind)} tone="kind" />}
                </span>
                {f.name && <span className="truncate font-mono text-2xs text-subtle">input.artifacts.{f.name}</span>}
                {f.readers.length === 0 ? (
                  <span className="text-2xs text-subtle">Attached, but no step has read it{f.kind ? "" : " yet"}.</span>
                ) : (
                  <ul className="flex flex-col gap-0.5">
                    {f.readers.map((r) => {
                      const made = PRODUCES[nodeTypes.get(r.nodeId) ?? ""];
                      return (
                        <li key={r.nodeId} className="flex min-w-0 flex-wrap items-center gap-1.5 text-2xs text-muted-foreground">
                          <ArrowRight className="size-3 shrink-0 text-kind/70" aria-hidden="true" />
                          <button type="button" onClick={() => onSelectNode(r.nodeId)} className="font-mono text-foreground underline-offset-2 hover:underline"
                                  title="Show this step">{r.nodeId}</button>
                          {made && <><span aria-hidden="true">→</span><KindChip kind={made} tone="kind" /><span className="sr-only">produced {DATA_KIND[made].label}</span></>}
                          {r.note && <span className="truncate font-mono text-subtle">{r.note}</span>}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}
