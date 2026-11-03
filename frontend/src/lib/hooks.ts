import { useEffect, useRef, useState } from "react";
import { get } from "./api";
import { live } from "./ws";

/** Subscribe to a live topic; seeds from a REST endpoint for instant first paint. */
export function useLive<T>(topic: string, type: string, seed?: string, filter?: (d: any) => boolean): T | null {
  const [data, setData] = useState<T | null>(null);
  const filterRef = useRef(filter);
  filterRef.current = filter;
  useEffect(() => {
    let alive = true;
    if (seed) get<T>(seed).then((d) => alive && setData(d)).catch(() => undefined);
    live.subscribe([topic]);
    const off = live.on(type, (d) => {
      if (!filterRef.current || filterRef.current(d)) setData(d as T);
    });
    return () => {
      alive = false;
      off();
      if (topic.includes(":")) live.unsubscribe([topic]);
    };
  }, [topic, type, seed]);
  return data;
}

/** GET a resource; `reload()` refetches. */
export function useApi<T>(path: string | null, deps: unknown[] = []): { data: T | null; error: string | null; loading: boolean; reload: () => void } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    setLoading(true);
    get<T>(path)
      .then((d) => alive && (setData(d), setError(null)))
      .catch((e) => alive && setError(e.message))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, n, ...deps]);
  return { data, error, loading, reload: () => setN((x) => x + 1) };
}

/** Re-render every `ms` (countdowns, ages). */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(t);
  }, [ms]);
  return now;
}

export function useWsStatus(): string {
  const [s, setS] = useState<string>(live.status);
  useEffect(() => live.onStatus(setS), []);
  return s;
}
