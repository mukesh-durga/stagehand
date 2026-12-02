import { useEffect } from "react";

import { useAppStore } from "@/stores/appStore";

/** Check health on mount and every `intervalMs` while the tab is visible. */
export function useHealthPolling(intervalMs = 30_000): void {
  const refresh = useAppStore((s) => s.refreshHealth);
  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void refresh();
    }, intervalMs);
    const onVisible = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refresh, intervalMs]);
}
