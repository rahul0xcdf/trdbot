"use client";
/**
 * Engine status in the browser: ONE Server-Sent Events connection
 * (/api/engine/stream) shared by every component, falling back to polling
 * /api/engine/status if the stream fails. Liveness is recomputed every 5 s
 * from the last heartbeat, so an engine that goes silent visibly turns
 * STALE → OFFLINE even when no new event arrives.
 */
import { useEffect, useState } from "react";
import { create } from "zustand";
import { liveness, type EngineStatus } from "./engine-types";

interface S {
  status: EngineStatus | null;
  transport: "sse" | "poll" | "idle";
  error: string | null;
  set: (s: EngineStatus) => void;
}

const useStore = create<S>((set) => ({
  status: null,
  transport: "idle",
  error: null,
  set: (s) => set({ status: s, error: null }),
}));

let users = 0;
let es: EventSource | null = null;
let poll: ReturnType<typeof setInterval> | null = null;

async function fetchOnce() {
  try {
    const r = await fetch("/api/engine/status", { cache: "no-store" });
    if (r.ok) useStore.getState().set((await r.json()) as EngineStatus);
  } catch (e) {
    useStore.setState({ error: (e as Error).message });
  }
}

function startPolling() {
  if (poll) return;
  useStore.setState({ transport: "poll" });
  fetchOnce();
  poll = setInterval(fetchOnce, 15_000);
}

function connect() {
  if (typeof window === "undefined" || es || poll) return;
  if (!("EventSource" in window)) return startPolling();
  fetchOnce();
  es = new EventSource("/api/engine/stream");
  let fails = 0;
  es.addEventListener("status", (ev) => {
    fails = 0;
    useStore.setState({ transport: "sse" });
    useStore.getState().set(JSON.parse((ev as MessageEvent).data) as EngineStatus);
  });
  es.onerror = () => {
    // the server closes the stream every ~55 s and EventSource reconnects; give up only on repeated failures
    if (++fails >= 4) {
      es?.close();
      es = null;
      startPolling();
    }
  };
}

function disconnect() {
  es?.close();
  es = null;
  if (poll) clearInterval(poll);
  poll = null;
  useStore.setState({ transport: "idle" });
}

/** Current engine status; recomputes the heartbeat age every 5 s. */
export function useEngineStatus() {
  const raw = useStore((s) => s.status);
  const transport = useStore((s) => s.transport);
  const error = useStore((s) => s.error);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    users++;
    connect();
    const id = setInterval(() => setNow(Date.now()), 5_000);
    const onVis = () => document.visibilityState === "visible" && fetchOnce();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
      if (--users === 0) disconnect();
    };
  }, []);
  const status = raw ? liveness(raw.heartbeat, raw.received_at, now, raw.state_generated_at) : null;
  return { status, transport, error };
}

/** The engine's full state (structure, zones, decisions), refreshed when it changes. */
export function useEngineState<T = Record<string, unknown>>(opts: { candles?: boolean } = {}) {
  const { status } = useEngineStatus();
  const stamp = status?.state_generated_at ?? null;
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let dead = false;
    fetch(`/api/engine${opts.candles ? "" : "?candles=0"}`, { cache: "no-store" })
      .then((r) => r.json())
      .then((j) => !dead && setData(j.state as T))
      .catch((e) => !dead && setError((e as Error).message));
    return () => {
      dead = true;
    };
  }, [stamp, opts.candles]);
  return { state: data, error, status };
}
