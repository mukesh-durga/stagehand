import { X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { JsonView } from "@/components/ui/json";
import { cn } from "@/lib/utils";
import type { TraceEvent } from "@/types";

import { eventKind } from "./eventStyle";
import { MediaEventSummary } from "./MediaEventSummary";

interface TraceEventDetailProps {
  event: TraceEvent;
  onClose: () => void;
}

function Row({ label, value }: { label: string; value: React.ReactNode }) {
  if (value === "" || value === null || value === undefined) return null;
  return (
    <div className="flex justify-between gap-3 py-1 text-xs">
      <span className="text-muted-foreground">{label}</span>
      <span className="break-all text-right font-mono">{value}</span>
    </div>
  );
}

export function TraceEventDetail({ event, onClose }: TraceEventDetailProps) {
  const kind = eventKind(event.event_type);
  return (
    <aside key={event.event_id} className="panel flex w-full shrink-0 animate-slide-in-right flex-col gap-2 overflow-auto p-4 lg:w-80">
      <div className="flex items-center justify-between gap-2">
        <span className="flex min-w-0 items-center gap-2 font-mono text-sm font-medium">
          <span className={cn(kind.cls, "shrink-0 rounded bg-kind/15 px-1.5 py-px text-[9.5px] tracking-wider text-kind")}>{kind.tag}</span>
          <span className="truncate">{event.event_type}</span>
        </span>
        <Button size="icon" variant="ghost" onClick={onClose} title="Close">
          <X className="h-4 w-4" />
        </Button>
      </div>

      <MediaEventSummary event={event} />

      <div className="flex flex-col divide-y divide-border">
        <Row label="event_id" value={event.event_id} />
        <Row label="node_id" value={event.node_id} />
        <Row label="status" value={event.status} />
        <Row label="timestamp" value={new Date(event.timestamp).toLocaleString()} />
        <Row label="latency_ms" value={event.latency_ms || ""} />
        <Row label="model_name" value={event.model_name} />
        <Row label="tool_name" value={event.tool_name} />
        <Row label="input_tokens" value={event.input_tokens || ""} />
        <Row label="output_tokens" value={event.output_tokens || ""} />
        <Row
          label="estimated_cost_usd"
          value={event.estimated_cost_usd ? `$${event.estimated_cost_usd.toFixed(6)}` : ""}
        />
        <Row label="retry_count" value={event.retry_count || ""} />
        <Row label="error_message" value={event.error_message} />
      </div>

      <div className="mt-2">
        <span className="text-xs text-muted-foreground">metadata_json</span>
        <JsonView data={event.metadata_json ?? {}} className="mt-1" />
      </div>
    </aside>
  );
}
