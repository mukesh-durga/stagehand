import { AlertTriangle, Check, Paperclip, X } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Select } from "@/components/ui/select";
import { acceptKind, artifactDataKind, KindChip, KindGlyph } from "@/features/media/modality";
import { listArtifacts } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useBuilderStore } from "@/stores/builderStore";
import type { Artifact } from "@/types";

import { ArtifactThumb, artifactFacts } from "../files/ArtifactPreview";
import { UploadDropzone } from "../files/UploadDropzone";
import type { ArtifactSlot } from "./mediaGraph";

export { artifactSlots, type ArtifactSlot } from "./mediaGraph";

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
        className="max-w-xl"
        footer={
          <>
            <span className={cn("mr-auto flex items-center gap-1.5 text-xs", complete ? "text-success" : "text-muted-foreground")} role="status">
              {complete && <Check className="size-3.5" aria-hidden="true" />}
              {filled} of {slots.length} attached
            </span>
            <Button size="sm" onClick={() => setOpen(false)}>Done</Button>
          </>
        }
      >
        <div className="kind-media flex max-h-[62vh] flex-col gap-3 overflow-y-auto pr-1">
          {slots.map((s) => {
            const chosen = mine.find((a) => a.id === runArtifacts[s.name]);
            const options = mine.filter((a) => s.accepts.includes(kindOf(a)));
            const conflict = s.accepts.length === 0;
            return (
              <section key={s.name} aria-label={`input.artifacts.${s.name}`}
                       className={cn("flex flex-col gap-2.5 rounded-xl border bg-surface/60 p-3 transition-colors duration-base", chosen ? "border-kind/35" : "border-border")}>
                <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
                  <span className="font-mono text-sm text-foreground"><span className="text-subtle">input.artifacts.</span>{s.name}</span>
                  <span className="flex flex-wrap items-center gap-1">
                    {conflict ? (
                      <span className="flex items-center gap-1 text-2xs text-warning"><AlertTriangle className="size-3" aria-hidden="true" /> accepts nothing (steps disagree)</span>
                    ) : (
                      <>
                        <span className="text-2xs text-subtle">accepts</span>
                        {s.accepts.map((k) => <KindChip key={k} kind={acceptKind(k)} tone="kind" />)}
                      </>
                    )}
                  </span>
                </div>
                <span className="text-2xs text-subtle">read by <span className="font-mono text-muted-foreground">{s.steps.join(", ")}</span></span>

                {chosen && (
                  <div className="flex animate-fade-in items-center gap-3 rounded-lg border border-border bg-surface-raised p-2">
                    <ArtifactThumb artifact={chosen} className="size-12 shrink-0" />
                    <div className="flex min-w-0 flex-1 flex-col">
                      <span className="flex items-center gap-1.5 truncate text-sm font-medium">
                        <KindGlyph kind={artifactDataKind(chosen)} className="text-kind" /> <span className="truncate">{chosen.filename}</span>
                      </span>
                      <span className="font-mono text-2xs text-subtle">{artifactFacts(chosen)}</span>
                    </div>
                    <Button size="icon" variant="ghost" className="size-8 shrink-0" aria-label={`Clear ${s.name}`} onClick={() => setRunArtifact(s.name, null)}>
                      <X className="size-3.5" />
                    </Button>
                  </div>
                )}

                <div className="grid gap-2 sm:grid-cols-[1fr_auto] sm:items-stretch">
                  <Select
                    aria-label={`File for ${s.name}`}
                    value={runArtifacts[s.name] ?? ""}
                    disabled={conflict}
                    onChange={(e) => setRunArtifact(s.name, e.target.value || null)}
                  >
                    <option value="">{options.length ? "— choose from your files —" : "— no matching file uploaded yet —"}</option>
                    {options.map((a) => (
                      <option key={a.id} value={a.id}>{a.filename} ({artifactFacts(a)})</option>
                    ))}
                  </Select>
                  <UploadDropzone
                    compact
                    label="Upload"
                    className="sm:w-36"
                    onUploaded={(a) => {
                      setMine((xs) => [a, ...xs.filter((x) => x.id !== a.id)]);
                      if (s.accepts.includes(kindOf(a))) setRunArtifact(s.name, a.id);
                    }}
                  />
                </div>
              </section>
            );
          })}
        </div>
      </Dialog>
    </>
  );
}
