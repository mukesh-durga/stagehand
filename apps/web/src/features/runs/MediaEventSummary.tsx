import { ArrowRight, Check, X } from "lucide-react";

import { cn } from "@/lib/utils";
import type { TraceEvent } from "@/types";

type Meta = Record<string, unknown>;

function asMeta(m: unknown): Meta {
  if (typeof m === "string") {
    try {
      return JSON.parse(m) as Meta;
    } catch {
      return {};
    }
  }
  return m && typeof m === "object" ? (m as Meta) : {};
}

function Line({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 py-1.5 text-xs">
      <span className="text-muted-foreground">{label}</span>
      <span className="text-foreground">{children}</span>
    </div>
  );
}

const list = (v: unknown) => (Array.isArray(v) ? v.map(String) : []);

/**
 * Plain-language reading of capability, resource and media events, shown above
 * the raw metadata in the event inspector. Returns null for other events.
 */
export function MediaEventSummary({ event }: { event: TraceEvent }) {
  const m = asMeta(event.metadata_json);
  switch (event.event_type) {
    case "capability_filtered": {
      const excluded = (m.excluded_models ?? {}) as Record<string, string>;
      const states = (m.capability_states ?? {}) as Record<string, string>;
      const needed = list(m.required_capabilities);
      const names = Object.keys(excluded);
      return (
        <div className="flex flex-col divide-y divide-border rounded-lg border border-border px-3" data-testid="capability-decision">
          <Line label="This step needs">
            <span className="flex flex-wrap gap-1">
              {needed.length ? needed.map((c) => (
                <span key={c} className={cn("inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 font-mono text-[10px] ring-1 ring-inset",
                  states[c] === "verified" ? "bg-success/10 text-success ring-success/30" : "bg-surface-raised text-muted-foreground ring-border")}>
                  {states[c] === "verified" && <Check className="size-2.5" aria-hidden="true" />}
                  {c.replace(/_/g, " ")}{states[c] ? `: ${states[c]}` : ""}
                </span>
              )) : "—"}
            </span>
          </Line>
          <Line label="Chosen">
            <span className="font-mono">{String(m.selected_model ?? event.model_name ?? "—")}</span>
            {m.selected_resource ? <span className="ml-1.5 text-muted-foreground">({m.selected_resource === "byok" ? "your key" : "hosted, free"})</span> : null}
          </Line>
          {typeof m.reason === "string" && m.reason && <Line label="Why">{m.reason}</Line>}
          {names.length > 0 && (
            <Line label={`Not eligible (${names.length})`}>
              <details open={names.length <= 3}>
                <summary className="cursor-pointer select-none text-muted-foreground">models and processors that cannot do this step</summary>
                <ul className="mt-1 flex flex-col gap-1">
                  {Object.entries(excluded).map(([model, why]) => (
                    <li key={model} className="flex gap-1.5">
                      <X className="mt-0.5 size-3 shrink-0 text-destructive" aria-hidden="true" />
                      <span><span className="font-mono">{model}</span> <span className="text-muted-foreground">— {why}</span></span>
                    </li>
                  ))}
                </ul>
              </details>
            </Line>
          )}
        </div>
      );
    }
    case "resource_switched": {
      const own = m.selected_resource === "byok";
      const lane = (r: unknown) => (r === "byok" ? "your provider key" : r === "free" ? "hosted, free" : String(r ?? "?"));
      return (
        <div className="flex flex-col divide-y divide-border rounded-lg border border-warning/40 bg-warning/[0.06] px-3" data-testid="resource-decision">
          <Line label="Moved">
            <span className="inline-flex flex-wrap items-center gap-1.5">
              <span className="rounded-md border border-border bg-surface-raised px-1.5 py-px font-mono text-[10px]">{lane(m.from_resource)}</span>
              <ArrowRight className="size-3 text-warning" aria-hidden="true" />
              <span className="rounded-md border border-warning/40 bg-warning/10 px-1.5 py-px font-mono text-[10px] text-warning">{lane(m.selected_resource)}</span>
              {m.selected_model ? <span className="font-mono text-muted-foreground">{String(m.selected_model)}</span> : null}
            </span>
          </Line>
          {typeof m.reason === "string" && <Line label="Because">{m.reason}</Line>}
          <Line label="Who pays">
            {own
              ? "Your provider bills this call. Stagehand records an estimate from token counts; the provider's invoice is the actual amount."
              : "Nobody per call: a Stagehand-hosted model, counted against the daily quota."}
          </Line>
          {own && <Line label="Allowed by">This step is in auto mode, on a key you marked for auto-routing or named in the step.</Line>}
        </div>
      );
    }
    case "document_processed": {
      const methods = (m.methods ?? {}) as Record<string, number>;
      return (
        <div className="flex flex-col divide-y divide-border rounded-lg border border-border px-3">
          <Line label="Document">{String(m.filename ?? "")} · {String(m.pages_read ?? "?")} of {String(m.page_count ?? "?")} pages read{m.truncated ? " (truncated)" : ""}</Line>
          <Line label="How pages were read">{Object.entries(methods).map(([k, n]) => `${k}: ${n}`).join(", ") || "—"}</Line>
          {list(m.pages_without_text).length > 0 && <Line label="Pages without readable text">{list(m.pages_without_text).join(", ")}</Line>}
          {m.mode ? <Line label="Mode">{String(m.mode)}{m.cache_hits ? ` · ${String(m.cache_hits)} cached` : ""}</Line> : null}
        </div>
      );
    }
    case "transcription_completed":
      return (
        <div className="flex flex-col divide-y divide-border rounded-lg border border-border px-3">
          <Line label="Audio">{String(m.filename ?? "")}{typeof m.audio_seconds === "number" ? ` · ${m.audio_seconds.toFixed(1)} s` : ""}</Line>
          <Line label="Result">
            language {String(m.language ?? "?")} · {String(m.segment_count ?? "?")} segments
            {m.cache_hit ? " · cached" : typeof m.processing_ms === "number" ? ` · ${m.processing_ms} ms` : ""}
          </Line>
          <Line label="Scope">Speech to text only; tone and non-speech sound are not analysed.</Line>
        </div>
      );
    case "retrieval_completed":
      return (
        <div className="flex flex-col divide-y divide-border rounded-lg border border-border px-3">
          <Line label="Found">
            {String(m.result_count ?? 0)} passages from {String(m.chunks_scanned ?? "?")} scanned
            {m.scan_capped ? " (scan capped)" : ""}
          </Line>
          {typeof m.top_score === "number" && <Line label="Best score">{m.top_score.toFixed(3)}</Line>}
          <Line label="Searched">{m.scope === "library" ? "your whole library" : "this run's artifacts"}</Line>
        </div>
      );
    case "artifact_loaded":
      return (
        <div className="flex flex-col divide-y divide-border rounded-lg border border-border px-3">
          <Line label="File">
            <span className="inline-flex items-center gap-1.5">
              <Check className="size-3 text-success" aria-hidden="true" />
              {String(m.filename ?? m.artifact_id ?? "")} <span className="text-muted-foreground">({String(m.kind ?? "")}, {String(m.media_type ?? "")})</span>
            </span>
          </Line>
          <Line label="Passed by">reference (id and checksum); the content never enters the trace</Line>
        </div>
      );
  }
  return null;
}
