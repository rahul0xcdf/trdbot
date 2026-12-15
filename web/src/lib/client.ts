"use client";
/**
 * Client data hooks. Polling (not websockets) because the engine publishes a
 * handful of times a day and Vercel functions are request/response.
 */
import { useCallback, useEffect, useState } from "react";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { livePollMs, marketClock } from "./market-hours";
import type { DeskPayload, PaperSettings, PaperTrade } from "./desk-types";
import type { CandleSeries, Quote, TerminalState } from "./types";

/* ── Terminal state (engine snapshots) ───────────────────────────────────── */

interface TerminalStore {
  state: TerminalState | null;
  lastPoll: number;
  error: string | null;
  set: (s: TerminalState) => void;
  poll: () => Promise<void>;
}

export const useTerminal = create<TerminalStore>((set, get) => ({
  state: null,
  lastPoll: 0,
  error: null,
  set: (s) => set({ state: s, lastPoll: Date.now() }),
  poll: async () => {
    const cur = get().state;
    try {
      const r = await fetch(`/api/latest${cur ? `?v=${encodeURIComponent(cur.version)}` : ""}`, { cache: "no-store" });
      const j = await r.json();
      if (j.unchanged) set({ lastPoll: Date.now(), error: null, state: cur ? { ...cur, server_time: j.server_time } : cur });
      else set({ state: j as TerminalState, lastPoll: Date.now(), error: null });
    } catch (e) {
      set({ error: (e as Error).message });
    }
  },
}));

/** Poll /api/latest every 30 s (and on tab focus) while the app is open. */
export function useTerminalPolling(initial: TerminalState) {
  useEffect(() => {
    const cur = useTerminal.getState().state;
    if (!cur || cur.server_time < initial.server_time) useTerminal.setState({ state: initial, lastPoll: Date.now() });
  }, [initial]);
  useEffect(() => {
    const poll = useTerminal.getState().poll;
    const id = setInterval(poll, 30_000);
    const onVis = () => document.visibilityState === "visible" && poll();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, []);
  const live = useTerminal((s) => s.state);
  return live && live.server_time >= initial.server_time ? live : initial;
}

/* ── Raw market data (Yahoo) ─────────────────────────────────────────────── */

/** Several panels poll the same URL (candles for the chart, the verdict, the flow read): share one request. */
const shared = new Map<string, { at: number; p: Promise<unknown> }>();
function fetchShared<T>(url: string, maxAgeMs: number): Promise<T> {
  const hit = shared.get(url);
  if (hit && Date.now() - hit.at < maxAgeMs) return hit.p as Promise<T>;
  const p = fetch(url, { cache: "no-store" }).then((r) => {
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json() as Promise<T>;
  });
  shared.set(url, { at: Date.now(), p });
  p.catch(() => shared.delete(url));
  return p;
}

function usePolled<T>(url: string | null, intervalMs: number) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(!!url);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(
    async (fresh = false) => {
      if (!url) return;
      if (fresh) shared.delete(url);
      try {
        setData(await fetchShared<T>(url, Math.min(10_000, intervalMs / 2)));
        setError(null);
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setLoading(false);
      }
    },
    [url, intervalMs],
  );
  useEffect(() => {
    setLoading(!!url);
    load();
    if (!url) return;
    const id = setInterval(() => load(), intervalMs);
    return () => clearInterval(id);
  }, [url, intervalMs, load]);
  // an explicit reload (e.g. after saving settings) always goes to the server
  const reload = useCallback(() => load(true), [load]);
  return { data, loading, error, reload };
}

export function useQuotes(params: { group?: "india" | "global" | "sectors" | "all"; keys?: string[] }) {
  const phase = marketClock().phase;
  const qs = new URLSearchParams();
  if (params.group) qs.set("group", params.group);
  if (params.keys?.length) qs.set("keys", params.keys.join(","));
  const url = params.group || params.keys?.length ? `/api/market/quotes?${qs}` : null;
  const r = usePolled<{ quotes: Quote[]; fetched_at: string }>(url, livePollMs(phase));
  const map = new Map((r.data?.quotes ?? []).map((q) => [q.symbol, q]));
  return { ...r, quotes: r.data?.quotes ?? [], map, fetchedAt: r.data?.fetched_at ?? null };
}

export function useCandles(key: string | null, tf: string) {
  const phase = marketClock().phase;
  const ms = tf === "1D" || tf === "5D" ? livePollMs(phase) : 10 * 60_000;
  return usePolled<CandleSeries>(key ? `/api/market/candles?key=${encodeURIComponent(key)}&tf=${tf}` : null, ms);
}

/* ── Watchlist (per-browser, localStorage via zustand persist) ───────────── */

interface WatchlistStore {
  keys: string[];
  add: (k: string) => void;
  remove: (k: string) => void;
  move: (k: string, dir: -1 | 1) => void;
}

export const useWatchlist = create<WatchlistStore>()(
  persist(
    (set) => ({
      keys: ["NIFTY", "BANKNIFTY", "FINNIFTY", "RELIANCE", "HDFCBANK", "INFY"],
      add: (k) => set((s) => ({ keys: s.keys.includes(k) ? s.keys : [...s.keys, k] })),
      remove: (k) => set((s) => ({ keys: s.keys.filter((x) => x !== k) })),
      move: (k, dir) =>
        set((s) => {
          const i = s.keys.indexOf(k);
          const j = i + dir;
          if (i < 0 || j < 0 || j >= s.keys.length) return s;
          const keys = [...s.keys];
          [keys[i], keys[j]] = [keys[j], keys[i]];
          return { keys };
        }),
    }),
    { name: "mt-watchlist" },
  ),
);

/* ── Clock tick for "x min ago" labels ───────────────────────────────────── */

export function useNow(ms = 15_000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

/* ── Live desk (live.py) ─────────────────────────────────────────────────── */


interface DeskStore {
  desk: DeskPayload | null;
  loaded: boolean;
  error: string | null;
  fetchedAt: number;
  poll: () => Promise<void>;
}

export const useDeskStore = create<DeskStore>((set, get) => ({
  desk: null,
  loaded: false,
  error: null,
  fetchedAt: 0,
  poll: async () => {
    const cur = get().desk;
    try {
      const r = await fetch(`/api/desk${cur ? `?v=${encodeURIComponent(cur.generated_at)}` : ""}`, { cache: "no-store" });
      const j = (await r.json()) as { desk?: DeskPayload | null; unchanged?: boolean; error?: string };
      if (j.unchanged) set({ loaded: true, error: null, fetchedAt: Date.now() });
      else set({ desk: j.desk ?? null, loaded: true, error: j.error ?? null, fetchedAt: Date.now() });
    } catch (e) {
      set({ loaded: true, error: (e as Error).message });
    }
  },
}));

/** The latest desk payload, polled every 30 s (and on tab focus) while a desk page is open. */
export function useDesk() {
  const s = useDeskStore();
  useEffect(() => {
    const poll = useDeskStore.getState().poll;
    poll();
    const id = setInterval(poll, 30_000);
    const onVis = () => document.visibilityState === "visible" && poll();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, []);
  return s;
}

export function usePaperTrades() {
  const r = usePolled<{ trades: PaperTrade[]; error?: string }>("/api/paper/trades?limit=1000", 60_000);
  return { trades: r.data?.trades ?? [], loading: r.loading, error: r.error ?? r.data?.error ?? null, reload: r.reload };
}

export function usePaperSettings() {
  return usePolled<{ settings: Partial<PaperSettings> | null; updated_at: string | null; protected: boolean; error?: string }>(
    "/api/paper/settings",
    10 * 60_000,
  );
}

export function useStocks() {
  const r = usePolled<{ stocks: import("./stock-types").StockRadar | null; error?: string }>("/api/stocks", 5 * 60_000);
  return { radar: r.data?.stocks ?? null, loading: r.loading, error: r.error ?? r.data?.error ?? null };
}

export function useLab() {
  const r = usePolled<{ lab: import("./desk-types").LabReport | null; error?: string }>("/api/lab", 10 * 60_000);
  return { lab: r.data?.lab ?? null, loading: r.loading, error: r.error ?? r.data?.error ?? null };
}
