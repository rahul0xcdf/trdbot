"use client";
/**
 * Terminal data hooks. Everything comes from the engine (Neon via /api/engine and /api/engine/data):
 * the browser never computes a level, signal or indicator of its own.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { EngineStatus } from "./engine-types";

/* eslint-disable @typescript-eslint/no-explicit-any */
export type Any = any;

export const useTermPrefs = create<{
  instrument: "NIFTY" | "SENSEX";
  tf: "5m" | "15m" | "1h" | "4h" | "1d";
  panels: Record<string, boolean>;
  layers: Record<string, boolean>;
  setInstrument: (i: "NIFTY" | "SENSEX") => void;
  setTf: (t: "5m" | "15m" | "1h" | "4h" | "1d") => void;
  toggle: (group: "panels" | "layers", key: string) => void;
}>()(
  persist(
    (set) => ({
      instrument: "NIFTY",
      tf: "5m",
      panels: { left: true, right: true, bottom: true },
      layers: { zones: true, levels: true, liquidity: true, vwap: true, ema: true, structure: true, setup: true, profile: true, fills: true },
      setInstrument: (instrument) => set({ instrument }),
      setTf: (tf) => set({ tf }),
      toggle: (group, key) => set((s) => ({ [group]: { ...s[group], [key]: !(s[group] as Record<string, boolean>)[key] } }) as Any),
    }),
    { name: "trdbot-terminal" },
  ),
);

function usePoll<T>(url: string | null, ms: number): { data: T | null; error: string | null; at: number; reload: () => void } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [at, setAt] = useState(0);
  const cur = useRef(url);
  cur.current = url;
  const load = useCallback(async () => {
    if (!cur.current) return;
    try {
      const r = await fetch(cur.current, { cache: "no-store" });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
      setData(j);
      setError(null);
      setAt(Date.now());
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  useEffect(() => {
    setData(null);
    if (!url) return;
    load();
    const id = setInterval(() => document.visibilityState === "visible" && load(), ms);
    return () => clearInterval(id);
  }, [url, ms, load]);
  return { data, error, at, reload: load };
}

/** The engine's full published state + liveness. candles=false keeps it light. */
export function useEngine(candles = false, ms = 10_000, instrument?: string) {
  const qs = new URLSearchParams();
  if (!candles) qs.set("candles", "0");
  if (instrument) qs.set("instrument", instrument);
  const r = usePoll<{ status: EngineStatus; state: Any | null }>(`/api/engine${qs.size ? `?${qs}` : ""}`, ms);
  return { status: r.data?.status ?? null, state: r.data?.state ?? null, error: r.error, at: r.at, reload: r.reload };
}

export function useView<T = Any>(view: string, params: Record<string, string | number | undefined> = {}, ms = 30_000) {
  const qs = new URLSearchParams({ view, ...Object.fromEntries(Object.entries(params).filter(([, v]) => v != null).map(([k, v]) => [k, String(v)])) });
  return usePoll<T>(`/api/engine/data?${qs}`, ms);
}

/* ── local engine control (localhost only) ─────────────────────────────── */

let csrf: string | null = null;

async function token(): Promise<string> {
  if (csrf) return csrf;
  const r = await fetch("/api/control/csrf", { cache: "no-store", credentials: "same-origin" });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || "control unavailable");
  csrf = j.csrf as string;
  return csrf;
}

export async function control(op: string, body?: unknown): Promise<{ ok: boolean; status: number; data: Any }> {
  try {
    const t = await token();
    const r = await fetch(`/api/control/${op}`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "x-csrf-token": t },
      body: JSON.stringify(body ?? {}),
    });
    const data = await r.json().catch(() => ({}));
    if (r.status === 403 && /CSRF/.test(data.error || "")) csrf = null;
    return { ok: r.ok, status: r.status, data };
  } catch (e) {
    return { ok: false, status: 0, data: { error: (e as Error).message } };
  }
}

export function useControlStatus(ms = 5_000) {
  return usePoll<Any>("/api/control/status", ms);
}
