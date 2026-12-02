import { StatusPill, type ExecState } from "@/components/ui/status";
import type { ServiceStatus } from "@/types";

const labels: Record<ServiceStatus, string> = {
  unknown: "Unknown",
  checking: "Checking…",
  online: "Online",
  offline: "Offline",
};

const states: Record<ServiceStatus, ExecState> = {
  unknown: "idle",
  checking: "queued",
  online: "completed",
  offline: "failed",
};

export function StatusBadge({ status }: { status: ServiceStatus }) {
  return <StatusPill state={states[status]} label={labels[status]} />;
}
