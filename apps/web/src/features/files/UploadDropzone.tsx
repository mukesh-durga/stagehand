import { CloudUpload, Loader2 } from "lucide-react";
import { useRef, useState, type DragEvent } from "react";

import { ApiError, uploadArtifact } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { Artifact } from "@/types";

/** What ingestion accepts (content is sniffed server-side; the extension alone is never trusted). */
export const UPLOAD_ACCEPT =
  "image/png,image/jpeg,image/webp,application/pdf,audio/wav,audio/x-wav,audio/flac,audio/ogg,audio/mpeg,text/plain,text/markdown,text/csv,.md,.csv,.txt";

/**
 * Drag-and-drop or click to upload. Files go to POST /artifacts one at a time;
 * the server checks type, size, page/duration limits and quota before storing.
 */
export function UploadDropzone({ onUploaded, compact = false, className }: {
  onUploaded: (a: Artifact) => void;
  compact?: boolean;
  className?: string;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [errors, setErrors] = useState<string[]>([]);

  const upload = async (files: FileList | File[]) => {
    setErrors([]);
    for (const f of Array.from(files)) {
      setBusy(f.name);
      try {
        onUploaded(await uploadArtifact(f));
      } catch (err) {
        const msg = err instanceof ApiError ? err.message : "Upload failed.";
        setErrors((e) => [...e, `${f.name}: ${msg}`]);
      }
    }
    setBusy(null);
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setOver(false);
    // One upload sequence at a time: a drop while busy would interleave two loops.
    if (busy === null && e.dataTransfer.files.length) void upload(e.dataTransfer.files);
  };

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
        aria-describedby={compact ? undefined : "upload-help"}
        className={cn(
          "kind-media flex w-full flex-col items-center justify-center gap-1.5 rounded-lg border border-dashed text-center transition-colors",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-violet/60",
          compact ? "px-3 py-3" : "px-6 py-8",
          over ? "border-kind/70 bg-kind/[0.08]" : "border-border-strong hover:border-kind/40 hover:bg-kind/[0.04]",
        )}
      >
        {busy ? (
          <Loader2 className="size-5 animate-spin text-kind" aria-hidden="true" />
        ) : (
          <CloudUpload className="size-5 text-kind" aria-hidden="true" />
        )}
        <span className="text-sm font-medium text-foreground" aria-live="polite">
          {busy ? `Uploading ${busy}…` : "Drop files or click to upload"}
        </span>
        {!compact && (
          <span id="upload-help" className="max-w-md text-xs leading-relaxed text-muted-foreground">
            Images (PNG, JPEG, WebP), PDFs, audio (WAV, FLAC, OGG, MP3) and text. Files are checked by content, stored
            privately for your account and treated as data: nothing in them is executed or followed as an instruction.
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
      {errors.length > 0 && (
        <ul role="alert" className="flex flex-col gap-1 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {errors.map((e) => (
            <li key={e}>{e}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
