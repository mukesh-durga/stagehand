import { AlertCircle, Check, CloudUpload, Loader2, X } from "lucide-react";
import { useEffect, useRef, useState, type DragEvent } from "react";

import { KindChip } from "@/features/media/modality";
import { ApiError, uploadArtifact } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { Artifact } from "@/types";

import { formatBytes } from "./ArtifactPreview";

/** What ingestion accepts (content is sniffed server-side; the extension alone is never trusted). */
export const UPLOAD_ACCEPT =
  "image/png,image/jpeg,image/webp,application/pdf,audio/wav,audio/x-wav,audio/flac,audio/ogg,audio/mpeg,text/plain,text/markdown,text/csv,.md,.csv,.txt";

interface QueueItem {
  key: string;
  name: string;
  size: number;
  status: "waiting" | "uploading" | "done" | "failed";
  message?: string;
}

/**
 * Drag-and-drop or click to upload. Files go to POST /artifacts one at a time;
 * the server checks type, size, page/duration limits and quota before storing.
 *
 * The queue under the drop area shows each file's real state. The upload
 * request reports no byte progress, so the active row shows an indeterminate
 * bar and a count ("2 of 5"), never an invented percentage.
 */
export function UploadDropzone({ onUploaded, compact = false, label, className }: {
  onUploaded: (a: Artifact) => void;
  compact?: boolean;
  /** Short button text for the compact variant. */
  label?: string;
  className?: string;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const clearTimer = useRef<number | null>(null);
  useEffect(() => () => { if (clearTimer.current) window.clearTimeout(clearTimer.current); }, []);

  const upload = async (files: FileList | File[]) => {
    if (clearTimer.current) window.clearTimeout(clearTimer.current);
    const batch = Array.from(files).map((f, i) => ({ file: f, key: `${Date.now()}-${i}-${f.name}` }));
    setQueue(batch.map(({ file, key }) => ({ key, name: file.name, size: file.size, status: "waiting" })));
    const set = (key: string, patch: Partial<QueueItem>) => setQueue((q) => q.map((x) => (x.key === key ? { ...x, ...patch } : x)));
    for (const { file, key } of batch) {
      setBusy(file.name);
      set(key, { status: "uploading" });
      try {
        onUploaded(await uploadArtifact(file));
        set(key, { status: "done" });
      } catch (err) {
        set(key, { status: "failed", message: err instanceof ApiError ? err.message : "Upload failed." });
      }
    }
    setBusy(null);
    // Finished rows leave after a moment; failures stay until dismissed.
    clearTimer.current = window.setTimeout(() => setQueue((q) => q.filter((x) => x.status === "failed")), 2600);
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setOver(false);
    // One upload sequence at a time: a drop while busy would interleave two loops.
    if (busy === null && e.dataTransfer.files.length) void upload(e.dataTransfer.files);
  };

  const done = queue.filter((x) => x.status === "done").length;
  const failed = queue.filter((x) => x.status === "failed");
  const position = queue.findIndex((x) => x.status === "uploading") + 1;

  return (
    <div className={cn("flex flex-col gap-2", className)}>
      <button
        type="button"
        onClick={() => input.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={onDrop}
        disabled={busy !== null}
        data-over={over || undefined}
        aria-describedby={compact ? undefined : "upload-help"}
        className={cn(
          "kind-media group relative flex w-full items-center justify-center overflow-hidden rounded-xl border border-dashed text-center",
          "transition-[border-color,background-color,box-shadow] duration-base ease-out",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-violet/60",
          compact ? "h-full min-h-10 gap-2 px-3 py-2" : "flex-col gap-2 px-6 py-6",
          over
            ? "border-kind/80 bg-kind/[0.09] shadow-glow-kind"
            : "border-border-strong bg-surface/40 hover:border-kind/45 hover:bg-kind/[0.04]",
        )}
      >
        {!compact && <span aria-hidden="true" className="pointer-events-none absolute inset-0 bg-dots opacity-40 [mask-image:radial-gradient(ellipse_at_center,black,transparent_72%)]" />}
        <span className={cn(
          "relative flex shrink-0 items-center justify-center rounded-xl text-kind transition-transform duration-base ease-out",
          compact ? "size-5" : "size-11 border border-kind/30 bg-kind/[0.1] shadow-e1",
          over && !compact && "-translate-y-1 scale-105",
        )}>
          {busy ? <Loader2 className="size-5 animate-spin" aria-hidden="true" /> : <CloudUpload className={compact ? "size-4" : "size-5"} aria-hidden="true" />}
        </span>
        <span className={cn("relative font-medium text-foreground", compact ? "truncate text-xs" : "text-sm")} aria-live="polite">
          {busy
            ? `Uploading ${busy}…`
            : over && !compact ? "Release to upload" : (compact && label) || "Drop files or click to upload"}
        </span>
        {!compact && (
          <span id="upload-help" className="relative flex max-w-xl flex-col items-center gap-2 text-xs leading-relaxed text-muted-foreground">
            <span className="flex flex-wrap items-center justify-center gap-1.5">
              <KindChip kind="image" tone="kind">PNG · JPEG · WebP</KindChip>
              <KindChip kind="pdf" tone="kind">PDF</KindChip>
              <KindChip kind="audio" tone="kind">WAV · FLAC · OGG · MP3</KindChip>
              <KindChip kind="text" tone="kind">TXT · MD · CSV</KindChip>
            </span>
            <span>
              Files are checked by content, stored privately for your account and treated as data: nothing in them is
              executed or followed as an instruction.
            </span>
          </span>
        )}
      </button>
      <input
        ref={input}
        type="file"
        multiple
        accept={UPLOAD_ACCEPT}
        className="hidden"
        onChange={(e) => {
          if (e.target.files?.length) void upload(e.target.files);
          e.target.value = "";
        }}
      />

      {!compact && queue.some((x) => x.status !== "failed") && (
        <div data-testid="upload-queue" className="panel flex flex-col overflow-hidden">
          <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-1.5">
            <span className="index-label"><b>Upload</b><span aria-hidden="true">/</span>{busy ? `${position} of ${queue.length}` : `${done} of ${queue.length} stored`}</span>
          </div>
          <ul className="flex flex-col divide-y divide-border/60">
            {queue.filter((x) => x.status !== "failed").map((x) => (
              <li key={x.key} className="relative flex animate-fade-up items-center gap-2.5 px-3 py-1.5 text-xs">
                {x.status === "done" ? <Check className="size-3.5 shrink-0 animate-pop-in text-success" aria-hidden="true" />
                  : x.status === "uploading" ? <Loader2 className="size-3.5 shrink-0 animate-spin text-kind" aria-hidden="true" />
                  : <span className="mx-[3px] size-2 shrink-0 rounded-full border border-border-strong" aria-hidden="true" />}
                {/* Name and state share one text node, so the name alone matches only the stored file below. */}
                <span className={cn("min-w-0 flex-1 truncate", x.status === "waiting" ? "text-subtle" : "text-foreground")}>
                  {`${x.name} · ${x.status === "done" ? "stored" : x.status}`}
                </span>
                <span className="shrink-0 font-mono text-2xs tabular-nums text-subtle">{formatBytes(x.size)}</span>
                {x.status === "uploading" && (
                  <span aria-hidden="true" className="absolute inset-x-0 bottom-0 h-px overflow-hidden bg-border">
                    <span className="absolute inset-y-0 w-1/3 bg-kind motion-safe:animate-indeterminate" />
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {failed.length > 0 && (
        <ul role="alert" className="flex flex-col gap-1 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {failed.map((x) => (
            <li key={x.key} className="flex items-start gap-2">
              <AlertCircle className="mt-px size-3.5 shrink-0" aria-hidden="true" />
              <span className="min-w-0 flex-1">{x.name}: {x.message}</span>
              <button type="button" aria-label={`Dismiss the error for ${x.name}`} onClick={() => setQueue((q) => q.filter((y) => y.key !== x.key))}
                      className="rounded p-0.5 text-destructive/80 hover:bg-destructive/15 hover:text-destructive">
                <X className="size-3" aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
