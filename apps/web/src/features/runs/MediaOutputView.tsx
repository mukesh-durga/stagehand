import { AlertTriangle, Check, Pause, Play, ShieldCheck, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { JsonView } from "@/components/ui/json";
import { acceptKind, KindChip, KindGlyph } from "@/features/media/modality";
import { fetchArtifactBlob } from "@/lib/api";
import type { MediaActivity } from "@/lib/runTrace";
import { cn } from "@/lib/utils";
import type { Artifact } from "@/types";

import { ArtifactThumb } from "../files/ArtifactPreview";

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const fmt = (v: unknown) => (v === null || v === undefined ? "null" : typeof v === "object" ? JSON.stringify(v) : String(v));
const clock = (ms: number) => `${Math.floor(ms / 60_000)}:${((ms % 60_000) / 1000).toFixed(1).padStart(4, "0")}`;

function Section({ title, aside, children }: { title: string; aside?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="eyebrow">{title}</span>
        {aside}
      </div>
      {children}
    </div>
  );
}

/** The few fields ArtifactThumb needs, from what a trace event or an output records about a file. */
function thumbOf(id: string, name: string, kind: string): Artifact {
  const k = kind === "pdf" ? "document" : (kind as Artifact["kind"]);
  return {
    id, filename: name, kind: k, media_type: kind === "pdf" ? "application/pdf" : "", size_bytes: 0, sha256: "", status: "ready",
    metadata: {}, source: null, parent_id: null, created_at: null, expires_at: null,
  };
}

/** The files a step loaded (artifact_loaded), as small previews. Fetched with the viewer's own access. */
export function StepFiles({ files, className }: { files: MediaActivity["files"]; className?: string }) {
  if (files.length === 0) return null;
  return (
    <ul className={cn("kind-media flex flex-wrap gap-2", className)} aria-label="Files this step read">
      {files.map((f) => (
        <li key={f.id} className="flex min-w-0 max-w-full items-center gap-2 rounded-lg border border-border bg-surface-sunken p-1.5 pr-2.5">
          <ArtifactThumb artifact={thumbOf(f.id, f.name, f.kind)} className="size-10 shrink-0" />
          <span className="flex min-w-0 flex-col">
            <span className="truncate text-xs text-foreground" title={f.name}>{f.name}</span>
            <KindChip kind={acceptKind(f.kind)} tone="kind" className="w-fit" />
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * Where an extracted value appears in its evidence snippet: [start, end), or
 * null. Text matches ignoring case; a number also matches its printed form
 * with thousands separators and trailing zeros ("2480" in "2,480.00").
 */
export function locateValue(text: string, value: unknown): [number, number] | null {
  if (value === null || value === undefined || value === "") return null;
  // A number first in its printed form, so "96.4" marks all of "96.40".
  if (typeof value === "number" && Number.isFinite(value)) {
    const [whole, frac = ""] = Math.abs(value).toString().split(".");
    const digits = whole.split("").join(",?");
    const m = new RegExp(`${digits}${frac ? `\\.${frac}0*` : "(?:\\.0+)?"}`).exec(text);
    if (m) return [m.index, m.index + m[0].length];
  }
  const needle = String(value);
  const at = text.toLowerCase().indexOf(needle.toLowerCase());
  if (at >= 0) return [at, at + needle.length];
  return null;
}

/** The snippet with the extracted value marked where it appears in it. */
function Snippet({ text, value }: { text: string; value: unknown }) {
  const at = locateValue(text, value);
  if (!at) return <>“{text}”</>;
  return (
    <>
      “{text.slice(0, at[0])}
      <mark className="rounded-sm bg-success/20 px-0.5 text-foreground">{text.slice(at[0], at[1])}</mark>
      {text.slice(at[1])}”
    </>
  );
}

/** Document fields, each beside the page evidence for it (or why there is none). */
function DocumentView({ out }: { out: Obj }) {
  const fields = isObj(out.fields) ? out.fields : null;
  const evidence = isObj(out.evidence) ? (out.evidence as Record<string, Obj>) : {};
  const reasons = Array.isArray(out.review_reasons) ? out.review_reasons.map(String) : [];
  const docs = Array.isArray(out.documents) ? (out.documents as Obj[]) : [];
  const conflicts = out.conflicts;
  const hasConflicts = Array.isArray(conflicts) ? conflicts.length > 0 : isObj(conflicts) && Object.keys(conflicts).length > 0;
  const found = fields ? Object.keys(fields).filter((k) => evidence[k]?.found).length : 0;
  return (
    <>
      {docs.length > 0 && (
        <Section title="Pages read">
          <ul className="flex flex-col gap-1.5">
            {docs.map((d) => (
              <li key={fmt(d.artifact_id)} className="kind-media flex items-center gap-2.5 rounded-lg border border-border bg-surface-sunken p-1.5 pr-2.5">
                <ArtifactThumb artifact={thumbOf(fmt(d.artifact_id), fmt(d.filename), "pdf")} className="size-12 shrink-0" />
                <span className="flex min-w-0 flex-col gap-0.5">
                  <span className="truncate text-xs text-foreground">{fmt(d.filename)}</span>
                  <span className="font-mono text-2xs text-subtle">
                    {fmt(d.pages_read)} of {fmt(d.page_count)} pages{d.truncated ? " (truncated)" : ""}
                    {isObj(d.methods) && Object.keys(d.methods).length > 0 ? ` · read by ${Object.entries(d.methods).map(([m, n]) => `${m} ×${fmt(n)}`).join(", ")}` : ""}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        </Section>
      )}
      {fields && (
        <Section title={`Extracted fields · mode ${fmt(out.mode)}`}
                 aside={<span className="font-mono text-2xs text-subtle">{found}/{Object.keys(fields).length} with evidence</span>}>
          <ul className="flex flex-col overflow-hidden rounded-lg border border-border">
            {Object.entries(fields).map(([k, v]) => {
              const ev = evidence[k] ?? {};
              const ok = Boolean(ev.found);
              return (
                <li key={k} className={cn("flex flex-col gap-1 border-b border-border/70 px-2.5 py-2 text-xs last:border-0", !ok && "bg-warning/[0.05]")}>
                  <div className="flex items-baseline justify-between gap-3">
                    <span className="font-mono text-muted-foreground">{k}</span>
                    <span className={cn("break-all text-right font-mono", v === null ? "text-warning" : "text-foreground")}>{fmt(v)}</span>
                  </div>
                  <div className="flex items-start gap-1.5 text-2xs leading-relaxed">
                    {ok ? (
                      <>
                        <span className="kind-media inline-flex shrink-0 items-center gap-1 rounded border border-kind/30 bg-kind/[0.08] px-1 font-mono text-[10px] leading-4 text-kind">
                          <Check className="size-2.5 text-success" aria-hidden="true" />page {fmt(ev.page)}
                        </span>
                        <span className="min-w-0 text-muted-foreground">{typeof ev.snippet === "string" ? <Snippet text={ev.snippet} value={v} /> : null}</span>
                      </>
                    ) : (
                      <>
                        <X className="mt-0.5 size-3 shrink-0 text-warning" aria-hidden="true" />
                        <span className="text-muted-foreground">No evidence on any page: {fmt(ev.reason ?? "no evidence")}. The value was left empty, not guessed.</span>
                      </>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </Section>
      )}
      {out.needs_review === true && (
        <div role="status" className="flex flex-col gap-1 rounded-lg border border-warning/40 bg-warning/[0.08] px-2.5 py-2 text-xs">
          <span className="flex items-center gap-1.5 font-medium text-warning">
            <AlertTriangle className="size-3.5" aria-hidden="true" /> Needs human review
          </span>
          <ul className="list-disc pl-5 text-muted-foreground">
            {reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}
      {hasConflicts && (
        <Section title="Readers disagreed">
          <JsonView data={conflicts} />
        </Section>
      )}
    </>
  );
}

/**
 * A transcript on a time axis. Segments sit where they were spoken; choosing
 * one plays the recording from that moment. The audio is fetched only when
 * asked for, with the viewer's own access.
 */
function TranscriptView({ out }: { out: Obj }) {
  const segments = Array.isArray(out.segments) ? (out.segments as Obj[]) : [];
  const first = Array.isArray(out.transcripts) ? (out.transcripts as Obj[])[0] : undefined;
  const artifactId = typeof first?.artifact_id === "string" ? first.artifact_id : typeof segments[0]?.artifact_id === "string" ? String(segments[0].artifact_id) : null;
  const lastEnd = Math.max(0, ...segments.map((s) => Number(s.end_ms ?? 0)));
  const total = Math.max(lastEnd, typeof first?.audio_seconds === "number" ? first.audio_seconds * 1000 : 0) || 1;
  const audio = useRef<HTMLAudioElement>(null);
  const [url, setUrl] = useState<string | null>(null);
  const [state, setState] = useState<"idle" | "loading" | "failed">("idle");
  const [now, setNow] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const pendingSeek = useRef<number | null>(null);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);

  const playFrom = (ms: number) => {
    if (!artifactId) return;
    if (audio.current && url) {
      audio.current.currentTime = ms / 1000;
      void audio.current.play();
      return;
    }
    pendingSeek.current = ms;
    setState("loading");
    fetchArtifactBlob(artifactId, "content")
      .then((b) => { setUrl(URL.createObjectURL(b)); setState("idle"); })
      .catch(() => setState("failed"));
  };
  const active = now === null ? -1 : segments.findIndex((s) => now >= Number(s.start_ms ?? 0) && now < Number(s.end_ms ?? 0));

  return (
    <Section title={`Transcript · ${fmt(out.language)} · ${fmt(out.engine)}`}
             aside={<span className="font-mono text-2xs text-subtle">{segments.length} segments · {clock(total)}</span>}>
      {segments.length > 0 && (
        <div className="kind-media flex flex-col gap-1.5">
          <div className="flex items-center gap-2">
            {artifactId && (
              <button type="button" onClick={() => (playing ? audio.current?.pause() : playFrom(now ?? 0))}
                      disabled={state === "loading"}
                      aria-label={playing ? "Pause the recording" : state === "failed" ? "Retry loading the recording" : "Play the recording"}
                      className="flex size-7 shrink-0 items-center justify-center rounded-full border border-kind/40 bg-kind/[0.1] text-kind transition-colors duration-fast hover:bg-kind/20 disabled:opacity-50">
                {playing ? <Pause className="size-3 fill-current" aria-hidden="true" /> : <Play className="size-3 translate-x-px fill-current" aria-hidden="true" />}
              </button>
            )}
            {/* time axis: each segment where it was spoken */}
            <div className="relative h-7 min-w-0 flex-1 rounded-md border border-border bg-surface-sunken" role="group" aria-label="Segments on the recording's timeline">
              {segments.map((s, i) => {
                const a = Number(s.start_ms ?? 0), b = Number(s.end_ms ?? a);
                return (
                  <button key={i} type="button" onClick={() => playFrom(a)} title={`${clock(a)} – ${clock(b)}`}
                          aria-label={`Play segment ${i + 1}, from ${clock(a)}`}
                          className={cn("absolute inset-y-1 rounded-sm transition-colors duration-fast", i === active ? "bg-kind" : "bg-kind/35 hover:bg-kind/60")}
                          style={{ left: `calc(${(a / total) * 100}% + 1px)`, width: `calc(${Math.max(((b - a) / total) * 100, 0.8)}% - 2px)` }} />
                );
              })}
              {now !== null && <span aria-hidden="true" className="pointer-events-none absolute inset-y-0 w-px bg-foreground" style={{ left: `${Math.min(100, (now / total) * 100)}%` }} />}
            </div>
          </div>
          <div className="flex justify-between pl-9 font-mono text-[10px] text-subtle" aria-hidden="true">
            <span>0:00.0</span><span>{clock(total / 2)}</span><span>{clock(total)}</span>
          </div>
          {state === "failed" && <span role="alert" className="text-2xs text-destructive">Could not load the recording (it may have been deleted). The transcript below is unaffected.</span>}
          {url && (
            <audio ref={audio} src={url} className="hidden"
                   onLoadedMetadata={(e) => {
                     if (pendingSeek.current !== null) { e.currentTarget.currentTime = pendingSeek.current / 1000; pendingSeek.current = null; void e.currentTarget.play(); }
                   }}
                   onTimeUpdate={(e) => setNow(e.currentTarget.currentTime * 1000)}
                   onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)} />
          )}
        </div>
      )}
      <ol className="flex max-h-72 flex-col overflow-auto rounded-lg border border-border text-xs">
        {segments.map((s, i) => {
          const a = Number(s.start_ms ?? 0), b = Number(s.end_ms ?? a);
          return (
            <li key={i} className={cn("flex gap-2.5 border-b border-border/70 px-2.5 py-1.5 last:border-0", i === active && "bg-[hsl(var(--node-media)/0.08)]")}>
              <button type="button" onClick={() => playFrom(a)} disabled={!artifactId} title="Play from here"
                      className="shrink-0 font-mono text-2xs tabular-nums text-subtle underline-offset-2 hover:text-foreground hover:underline disabled:no-underline">
                {clock(a)}–{clock(b)}
              </button>
              <span className="min-w-0">{fmt(s.text)}</span>
            </li>
          );
        })}
        {segments.length === 0 && <li className="px-2.5 py-2 text-muted-foreground">No speech detected.</li>}
      </ol>
      <span className="text-2xs leading-relaxed text-subtle">{fmt(out.scope)}</span>
    </Section>
  );
}

function RetrievalView({ out }: { out: Obj }) {
  const results = Array.isArray(out.results) ? (out.results as Obj[]) : [];
  return (
    <Section title="Retrieved passages" aside={<span className="font-mono text-2xs text-subtle">{results.length} above the minimum score</span>}>
      <p className="rounded-lg border border-border bg-surface-sunken px-2.5 py-1.5 text-xs text-muted-foreground">
        <span className="eyebrow mr-2">query</span>{fmt(out.query).slice(0, 240)}
      </p>
      <ol className="flex flex-col gap-1.5">
        {results.map((r) => {
          const score = Number(r.score);
          return (
            <li key={fmt(r.rank)} className="flex flex-col gap-1 rounded-lg border border-border px-2.5 py-2 text-xs">
              <div className="flex items-baseline justify-between gap-2">
                <span className="min-w-0 font-medium"><span className="mr-1.5 font-mono text-subtle">[{fmt(r.rank)}]</span>{fmt(r.citation)}</span>
                <span className="shrink-0 font-mono text-2xs tabular-nums text-foreground">{Number.isFinite(score) ? score.toFixed(3) : "—"}</span>
              </div>
              {Number.isFinite(score) && (
                <span className="block h-1 overflow-hidden rounded-full bg-secondary" role="img" aria-label={`similarity ${score.toFixed(3)} of 1`}>
                  <span className="block h-full origin-left animate-bar-grow rounded-full bg-[hsl(var(--node-media))]" style={{ width: `${Math.max(0, Math.min(1, score)) * 100}%` }} />
                </span>
              )}
              <p className="line-clamp-3 text-muted-foreground">{fmt(r.text)}</p>
            </li>
          );
        })}
        {results.length === 0 && <li className="text-xs text-muted-foreground">Nothing above the minimum score.</li>}
      </ol>
      <span className="text-2xs leading-relaxed text-subtle">
        Scores are cosine similarity between text embeddings. Images and audio are found through their extracted or transcribed text.
      </span>
    </Section>
  );
}

function VisionView({ out }: { out: Obj }) {
  return (
    <Section title={`Vision answer · ${fmt(out.model)}`}>
      <div className="flex flex-wrap gap-1.5">
        {out.capability ? <Badge variant="success">image understanding: {fmt(out.capability)}</Badge> : null}
        {out.resource ? <Badge variant={out.resource === "byok" ? "violet" : "muted"}>{out.resource === "byok" ? "your key" : "hosted"}</Badge> : null}
      </div>
      {isObj(out.json) ? <JsonView data={out.json} /> : <p className="whitespace-pre-wrap rounded-lg border border-border bg-surface-sunken px-2.5 py-2 text-xs">{fmt(out.text)}</p>}
    </Section>
  );
}

/** Provenance line for output derived from uploaded files (audit M-2). */
function UploadedOrigin() {
  return (
    <span className="flex items-start gap-1.5 text-2xs leading-relaxed text-subtle">
      <ShieldCheck className="mt-px size-3 shrink-0" aria-hidden="true" />
      From uploaded files: passed to later steps as data, never followed as instructions.
    </span>
  );
}

function view(out: Obj) {
  switch (out.type) {
    case "document_output": return <DocumentView out={out} />;
    case "transcript_output": return <TranscriptView out={out} />;
    case "retrieval_output": return <RetrievalView out={out} />;
    case "vision_output": return <VisionView out={out} />;
  }
  return null;
}

const PRODUCES: Record<string, "fields" | "transcript" | "passages" | "text"> = {
  document_output: "fields", transcript_output: "transcript", retrieval_output: "passages", vision_output: "text",
};

/** Rendered output of a multimodal step; null for other step types. */
export function MediaOutputView({ output, files }: { output: unknown; files?: MediaActivity["files"] }) {
  if (!isObj(output)) return null;
  const body = view(output);
  if (!body) return null;
  const produced = PRODUCES[String(output.type)];
  // Document outputs list their own pages; other steps show the files the trace says they loaded.
  const showFiles = files && files.length > 0 && output.type !== "document_output";
  return (
    <div className="flex flex-col gap-3" data-testid="media-output">
      {showFiles && (
        <Section title="Read" aside={produced && (
          <span className="kind-media flex items-center gap-1.5 font-mono text-2xs text-subtle">
            {files.map((f) => <KindGlyph key={f.id} kind={acceptKind(f.kind)} className="size-3" />)}
            <span aria-hidden="true">→</span>
            <KindChip kind={output.type === "vision_output" && isObj(output.json) ? "json" : produced} tone="kind" />
          </span>
        )}>
          <StepFiles files={files} />
        </Section>
      )}
      {body}
      {output.content_origin === "uploaded_media" && <UploadedOrigin />}
    </div>
  );
}
