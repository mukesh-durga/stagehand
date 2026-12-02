import { create } from "zustand";

import { dbHealthCheck, healthCheck } from "@/lib/api";
import type { ServiceStatus } from "@/types";

/** Health probes, injectable for tests. */
export interface HealthProbes {
  api: () => Promise<{ status: string }>;
  db: () => Promise<{ database?: string }>;
}

const defaultProbes: HealthProbes = { api: healthCheck, db: dbHealthCheck };

interface AppState {
  backendStatus: ServiceStatus;
  dbStatus: ServiceStatus;
  /** Message for the last failed check, if any. */
  healthError: string | null;
  /** When the last check finished (ms since epoch), or null. */
  healthCheckedAt: number | null;
  setBackendStatus: (status: ServiceStatus) => void;
  setDbStatus: (status: ServiceStatus) => void;
  /**
   * Check API and database health and update both indicators.
   *
   * Before Phase 28 only the Dashboard ran this check, so every other page
   * showed "unknown" until the Dashboard was visited (audit A-FE-5). The app
   * shell now runs it on start and periodically (useHealthPolling).
   * Concurrent calls share one in-flight check.
   */
  refreshHealth: (probes?: HealthProbes) => Promise<void>;
}

let inflight: Promise<void> | null = null;

export const useAppStore = create<AppState>((set, get) => ({
  backendStatus: "unknown",
  dbStatus: "unknown",
  healthError: null,
  healthCheckedAt: null,
  setBackendStatus: (status) => set({ backendStatus: status }),
  setDbStatus: (status) => set({ dbStatus: status }),
  refreshHealth: (probes = defaultProbes) => {
    if (inflight) return inflight;
    const run = async () => {
      // Keep a known status visible while re-checking; only show "checking" the first time.
      if (get().backendStatus === "unknown") set({ backendStatus: "checking", dbStatus: "checking" });
      try {
        const health = await probes.api();
        set({ backendStatus: health.status === "ok" ? "online" : "offline" });
      } catch {
        set({
          backendStatus: "offline",
          dbStatus: "offline",
          healthError: "Cannot reach the backend API. Is it running on the configured URL?",
          healthCheckedAt: Date.now(),
        });
        return;
      }
      try {
        const db = await probes.db();
        set({ dbStatus: db.database === "connected" ? "online" : "offline", healthError: null });
      } catch {
        set({ dbStatus: "offline", healthError: "The API is up but cannot reach its database." });
      }
      set({ healthCheckedAt: Date.now() });
    };
    inflight = run().finally(() => {
      inflight = null;
    });
    return inflight;
  },
}));
