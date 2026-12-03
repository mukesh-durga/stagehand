import {
  AudioLines, Braces, Captions, FileText, Image as ImageIcon, Quote, Type, Waypoints, type LucideIcon,
} from "lucide-react";

import { cn } from "@/lib/utils";
import type { Artifact } from "@/types";

/**
 * The kinds of data that move through a workflow: what an uploaded file is,
 * what a step reads and what it produces. One vocabulary (icon and word) for
 * the builder, the Files page, the run debugger and the landing page, so an
 * image, a PDF or a call can be followed from upload to answer.
 *
 * Modality is shown by icon and word, never by a colour of its own: colour
 * stays reserved for node kind and run state (docs/design-system.md).
 */
export type DataKind =
  | "text" | "image" | "pdf" | "audio"          // what enters
  | "transcript" | "fields" | "passages" | "json" | "vectors"; // what steps produce

export const DATA_KIND: Record<DataKind, { label: string; icon: LucideIcon; hint: string }> = {
  text: { label: "text", icon: Type, hint: "Plain text" },
  image: { label: "image", icon: ImageIcon, hint: "PNG, JPEG or WebP image" },
  pdf: { label: "PDF", icon: FileText, hint: "PDF document (text layer or scan)" },
  audio: { label: "audio", icon: AudioLines, hint: "Speech recording (WAV, FLAC, OGG, MP3)" },
  transcript: { label: "transcript", icon: Captions, hint: "Speech as text, with timestamps" },
  fields: { label: "fields", icon: Braces, hint: "Extracted fields, each with page evidence" },
  passages: { label: "passages", icon: Quote, hint: "Retrieved passages with citations" },
  json: { label: "JSON", icon: Braces, hint: "Structured output" },
  vectors: { label: "embeddings", icon: Waypoints, hint: "Text embeddings (search index)" },
};

/** The data kind of an uploaded file ("document" artifacts are PDFs). */
export function artifactDataKind(a: Pick<Artifact, "kind" | "media_type">): DataKind {
  if (a.kind === "image") return "image";
  if (a.kind === "audio") return "audio";
  if (a.kind === "document" || a.media_type === "application/pdf") return "pdf";
  return "text";
}

/** The API's accept names ("pdf", "image", "audio", "text") as data kinds. */
export const acceptKind = (name: string): DataKind => (name in DATA_KIND ? (name as DataKind) : "text");

/** The icon of a data kind. Decorative by default; pass `label` to name it for assistive tech. */
export function KindGlyph({ kind, className, label }: { kind: DataKind; className?: string; label?: boolean }) {
  const { icon: Icon, hint } = DATA_KIND[kind];
  return <Icon className={cn("size-3.5 shrink-0", className)} aria-hidden={label ? undefined : true} aria-label={label ? hint : undefined} />;
}

/**
 * Icon and word for a data kind. `tone="kind"` takes the colour of the
 * nearest `.kind-*` ancestor (a node, an edge); `"muted"` is neutral.
 */
export function KindChip({ kind, tone = "muted", className, children }: {
  kind: DataKind; tone?: "kind" | "muted"; className?: string; children?: React.ReactNode;
}) {
  return (
    <span
      title={DATA_KIND[kind].hint}
      className={cn(
        "inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-1.5 py-px font-mono text-[10px] leading-4",
        tone === "kind" ? "border-kind/25 bg-kind/[0.08] text-kind" : "border-border bg-surface-raised text-muted-foreground",
        className,
      )}
    >
      <KindGlyph kind={kind} className="size-3" />
      {children ?? DATA_KIND[kind].label}
    </span>
  );
}

/** "image · PDF → JSON": what a step reads and what it hands on. */
export function FlowRail({ reads, emits, className }: { reads: DataKind[]; emits: DataKind; className?: string }) {
  const sentence = `Reads ${reads.map((k) => DATA_KIND[k].label).join(", ")}; produces ${DATA_KIND[emits].label}`;
  return (
    <span role="img" aria-label={sentence} title={sentence} className={cn("inline-flex items-center gap-1.5 font-mono text-[10px] leading-4", className)}>
      <span className="inline-flex items-center gap-1 text-muted-foreground" aria-hidden="true">
        {reads.map((k) => <KindGlyph key={k} kind={k} className="size-3" />)}
      </span>
      <svg aria-hidden="true" viewBox="0 0 18 8" className="h-2 w-[18px] shrink-0 text-kind/70">
        <path d="M0 4h15M12 1l3.5 3L12 7" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <span className="inline-flex items-center gap-1 text-kind" aria-hidden="true">
        <KindGlyph kind={emits} className="size-3" />
        {DATA_KIND[emits].label}
      </span>
    </span>
  );
}
