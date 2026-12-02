import { useCallback, useEffect, useRef, useState } from "react";

export interface Polled<T> { data: T | undefined; error: string | null; loading: boolean; refresh: () => void; updatedAt: number | null }

/**
 * Fetch now and every `intervalMs` while the tab is visible. Keeps the last
 * good value on error (the error is reported separately), ignores responses
 * that arrive after unmount or after a newer request.
 */
export function usePolling<T>(fetcher: () => Promise<T>, intervalMs: number, deps: unknown[] = []): Polled<T> {
  const [data, setData] = useState<T | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const seq = useRef(0);
  const live = useRef(true);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const load = useCallback(fetcher, deps);

  const refresh = useCallback(() => {
    const mine = ++seq.current;
    load()
      .then((v) => {
        if (!live.current || mine !== seq.current) return;
        setData(v);
        setError(null);
        setUpdatedAt(Date.now());
      })
      .catch((e: unknown) => {
        if (!live.current || mine !== seq.current) return;
        setError(e instanceof Error ? e.message : "Request failed");
      })
      .finally(() => {
        if (live.current && mine === seq.current) setLoading(false);
      });
  }, [load]);

  useEffect(() => {
    live.current = true;
    refresh();
    if (intervalMs <= 0) return () => { live.current = false; };
    const t = window.setInterval(() => {
      if (document.visibilityState === "visible") refresh();
    }, intervalMs);
    return () => {
      live.current = false;
      window.clearInterval(t);
    };
  }, [refresh, intervalMs]);

  return { data, error, loading, refresh, updatedAt };
}
