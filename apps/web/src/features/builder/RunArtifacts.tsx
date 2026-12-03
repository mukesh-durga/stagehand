import { Paperclip, X } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Select } from "@/components/ui/select";
import { listArtifacts } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useBuilderStore } from "@/stores/builderStore";
import type { Artifact, WorkflowNode } from "@/types";

import { ArtifactThumb, artifactFacts } from "../files/ArtifactPreview";
import { UploadDropzone } from "../files/UploadDropzone";
import { MEDIA_ACCEPTS, MEDIA_NODE_TYPES } from "./nodeMeta";

export interface ArtifactSlot {
  name: string;
  /** Artifact kinds every step reading this name accepts ("pdf" = a PDF document). */
  accepts: string[];
  steps: string[];
}

/** The input.artifacts names the graph's media steps read. A step naming none reads every artifact ("file"). */
export function artifactSlots(nodes: Pick<WorkflowNode, "id" | "type" | "config">[]): ArtifactSlot[] {
  const slots = new Map<string, ArtifactSlot>();
  for (const n of nodes) {
    if (!MEDIA_NODE_TYPES.has(n.type)) continue;
    const raw = n.config.artifacts;
    const names = (Array.isArray(raw) ? raw : raw ? [raw] : []).filter(Boolean);
    if (names.length === 0 && n.type === "retrieve") continue; // retrieve may search the library or nothing
    for (const name of names.length ? names : ["file"]) {
      const cur = slots.get(name);
      const acc = MEDIA_ACCEPTS[n.type];
      if (cur) {
        cur.accepts = cur.accepts.filter((k) => acc.includes(k));
        cur.steps.push(n.id);
      } else slots.set(name, { name, accepts: [...acc], steps: [n.id] });
    }
  }
  return [...slots.values()];
}

const kindOf = (a: Artifact) => (a.kind === "document" && a.media_type === "application/pdf" ? "pdf" : a.kind);

/** "Files" control in the run bar: choose or upload the artifact each name refers to. */
export function RunArtifacts({ slots }: { slots: ArtifactSlot[] }) {
  const { runArtifacts, setRunArtifact } = useBuilderStore();
  const [open, setOpen] = useState(false);
  const [mine, setMine] = useState<Artifact[]>([]);

  useEffect(() => {
    // The API's largest page: the picker lists up to 500 of the newest files.
    if (open) listArtifacts(undefined, { limit: 500 }).then(setMine).catch(() => undefined);
  }, [open]);

  const filled = slots.filter((s) => runArtifacts[s.name]).length;
  const complete = filled === slots.length;
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        onClick={() => setOpen(true)}
        className={cn("kind-media", !complete && "border-kind/50 text-kind")}
        title="Choose the files this run reads"
      >
        <Paperclip className="size-3.5" /> Files {filled}/{slots.length}
      </Button>
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title="Files for this run"
        description="Each name is read by the steps listed. Files are sent by id; their content never enters the workflow or trace."
        footer={<Button size="sm" onClick={() => setOpen(false)}>Done</Button>}
      >
        <div className="flex flex-col gap-4">
          {slots.map((s) => {
            const chosen = mine.find((a) => a.id === runArtifacts[s.name]);
            const options = mine.filter((a) => s.accepts.includes(kindOf(a)));
            return (
              <div key={s.name} className="flex flex-col gap-2 rounded-lg border border-border p-3">
                <div className="flex items-baseline justify-between gap-2">
                  <span className="font-mono text-sm text-foreground">input.artifacts.{s.name}</span>
                  <span className="text-2xs text-subtle">read by {s.steps.join(", ")} · accepts {s.accepts.join(", ") || "nothing (steps disagree)"}</span>
                </div>
                <div className="flex items-center gap-2">
                  {chosen && <ArtifactThumb artifact={chosen} className="size-12 shrink-0" />}
                  <Select
                    aria-label={`File for ${s.name}`}
                    className="flex-1"
                    value={runArtifacts[s.name] ?? ""}
                    onChange={(e) => setRunArtifact(s.name, e.target.value || null)}
                  >
                    <option value="">— choose a file —</option>
                    {options.map((a) => (
                      <option key={a.id} value={a.id}>{a.filename} ({artifactFacts(a)})</option>
                    ))}
                  </Select>
                  {runArtifacts[s.name] && (
                    <Button size="icon" variant="ghost" className="size-8" aria-label={`Clear ${s.name}`} onClick={() => setRunArtifact(s.name, null)}>
                      <X className="size-3.5" />
                    </Button>
                  )}
                </div>
                <UploadDropzone
                  compact
                  onUploaded={(a) => {
                    setMine((xs) => [a, ...xs.filter((x) => x.id !== a.id)]);
                    if (s.accepts.includes(kindOf(a))) setRunArtifact(s.name, a.id);
                  }}
                />
              </div>
            );
          })}
        </div>
      </Dialog>
    </>
  );
}
