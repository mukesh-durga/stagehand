import { Loader2, Pause, Radio, RotateCw, WifiOff } from "lucide-react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { StreamState } from "@/lib/ws";

const LABEL: Record<StreamState, string> = {
  connecting: "connecting…",
  live: "live",
  reconnecting: "reconnecting…",
  paused: "paused",
  ended: "stream ended",
  disconnected: "disconnected",
};

/** The live stream's own state, so a quiet timeline is never ambiguous. */
export function StreamStatus({
  state,
  detail,
  onRetry,
}: {
  state: StreamState | null;
  detail?: string;
  onRetry?: () => void;
}) {
  if (!state || state === "ended") return null;
  const Icon =
    state === "live" ? Radio : state === "paused" ? Pause : state === "disconnected" ? WifiOff : Loader2;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs",
        state === "live" && "bg-primary/10 text-accent-foreground",
        (state === "connecting" || state === "reconnecting") && "bg-secondary text-muted-foreground",
        state === "paused" && "bg-amber-500/15 text-amber-500",
        state === "disconnected" && "bg-destructive/10 text-destructive",
      )}
      title={detail}
      data-testid="stream-status"
      data-state={state}
    >
      <Icon className={cn("h-3 w-3", (state === "connecting" || state === "reconnecting") && "animate-spin",
                          state === "live" && "animate-pulse")} />
      {LABEL[state]}
      {state === "disconnected" && onRetry && (
        <Button size="sm" variant="ghost" className="h-5 px-1.5 text-xs" onClick={onRetry}>
          <RotateCw className="h-3 w-3" /> retry
        </Button>
      )}
    </span>
  );
}
