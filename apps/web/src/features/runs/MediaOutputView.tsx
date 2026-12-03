import { AlertTriangle, Check, ShieldCheck, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const fmt = (v: unknown) => (v === null || v === undefined ? "null" : typeof v === "object" ? JSON.stringify(v) : String(v));

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-xs text-muted-foreground">{title}</span>
      {children}
    </div>
  );
}

/** Document fields beside the page evidence for each (or why there is none). */
function DocumentView({ out }: { out: Obj }) {
  const fields = isObj(out.fields) ? out.fields : null;
  const evidence = isObj(out.evidence) ? (out.evidence as Record<string, Obj>) : {};
  const reasons = Array.isArray(out.review_reasons) ? out.review_reasons.map(String) : [];
  return (
    <>
      {fields && (
        <Section title={`Extracted fields (mode ${fmt(out.mode)})`}>
          <ul className="flex flex-col gap-1.5">
            {Object.entries(fields).map(([k, v]) => {
              const ev = evidence[k] ?? {};
              return (
                <li key={k} className="rounded-md border border-border px-2.5 py-1.5 text-xs">
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="font-mono text-muted-foreground">{k}</span>
                    <span className="font-mono text-foreground">{fmt(v)}</span>
                  </div>
                  <div className="mt-0.5 flex items-start gap-1.5 text-2xs">
                    {ev.found ? (
                      <>
                        <Check className="mt-px size-3 shrink-0 text-success" aria-hidden="true" />
                        <span className="text-muted-foreground">page {fmt(ev.page)}: “{fmt(ev.snippet)}”</span>
                      </>
                    ) : (
                      <>
                        <X className="mt-px size-3 shrink-0 text-warning" aria-hidden="true" />
                        <span className="text-muted-foreground">{fmt(ev.reason ?? "no evidence")}</span>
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
        <div role="status" className="flex flex-col gap-1 rounded-md border border-warning/40 bg-warning/[0.08] px-2.5 py-2 text-xs">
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
      {Array.isArray(out.conflicts) && out.conflicts.length > 0 && (
        <Section title="Readers disagreed">
          <pre tabIndex={0} role="region" aria-label="Reader disagreements"
               className="overflow-x-auto rounded-md bg-surface-raised p-2 font-mono text-2xs">{JSON.stringify(out.conflicts, null, 2)}</pre>
        </Section>
      )}
    </>
  );
}

function TranscriptView({ out }: { out: Obj }) {
  const segments = Array.isArray(out.segments) ? (out.segments as Obj[]) : [];
  return (
    <Section title={`Transcript · ${fmt(out.language)} · ${fmt(out.engine)}`}>
      <ol className="flex max-h-72 flex-col gap-1 overflow-auto text-xs">
        {segments.map((s, i) => (
          <li key={i} className="flex gap-2">
            <span className="shrink-0 font-mono text-2xs text-subtle">
              {(Number(s.start_ms ?? 0) / 1000).toFixed(1)}s
            </span>
            <span>{fmt(s.text)}</span>
          </li>
        ))}
        {segments.length === 0 && <li className="text-muted-foreground">No speech detected.</li>}
      </ol>
      <span className="text-2xs text-subtle">{fmt(out.scope)}</span>
    </Section>
  );
}

function RetrievalView({ out }: { out: Obj }) {
  const results = Array.isArray(out.results) ? (out.results as Obj[]) : [];
  return (
    <Section title={`Retrieved for “${fmt(out.query).slice(0, 80)}”`}>
      <ol className="flex flex-col gap-1.5">
        {results.map((r) => (
          <li key={fmt(r.rank)} className="rounded-md border border-border px-2.5 py-1.5 text-xs">
            <div className="flex items-baseline justify-between gap-2">
              <span className="font-medium">[{fmt(r.rank)}] {fmt(r.citation)}</span>
              <span className="font-mono text-2xs text-muted-foreground">{Number(r.score).toFixed(3)}</span>
            </div>
            <p className="mt-0.5 line-clamp-3 text-muted-foreground">{fmt(r.text)}</p>
          </li>
        ))}
        {results.length === 0 && <li className="text-xs text-muted-foreground">Nothing above the minimum score.</li>}
      </ol>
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
      {isObj(out.json) ? (
        <pre tabIndex={0} role="region" aria-label="Vision answer (JSON)"
             className="overflow-x-auto rounded-md bg-surface-raised p-2 font-mono text-2xs">{JSON.stringify(out.json, null, 2)}</pre>
      ) : (
        <p className="whitespace-pre-wrap text-xs">{fmt(out.text)}</p>
      )}
    </Section>
  );
}

/** Provenance line for output derived from uploaded files (audit M-2). */
function UploadedOrigin() {
  return (
    <span className="flex items-center gap-1.5 text-2xs text-subtle">
      <ShieldCheck className="size-3 shrink-0" aria-hidden="true" />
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

/** Rendered output of a multimodal step; null for other step types. */
export function MediaOutputView({ output }: { output: unknown }) {
  if (!isObj(output)) return null;
  const body = view(output);
  if (!body) return null;
  return (
    <>
      {body}
      {output.content_origin === "uploaded_media" && <UploadedOrigin />}
    </>
  );
}
