"use client";
/**
 * Live index prices, as fast as the engine receives them.
 *
 * Local site: one EventSource on /api/live/stream → every Groww stream tick (milliseconds after the engine
 * gets it). Hosted site (or engine stopped): falls back to polling /api/live every 1.5 s. One connection is
 * shared by every component on the page.
 */
import { useEffect } from "react";
import { create } from "zustand";

export type Tick = { p: number; t: number; rx?: number; at: number };

type LiveState = {
  ticks: Record<string, Tick>;
  mode: "stream" | "poll" | "off";
  lagMs: number | null;
  set: (i: string, t: Tick, lag: number | null) => void;
  setMode: (m: LiveState["mode"]) => void;
};

export const useLive = create<LiveState>((set) => ({
  ticks: {},
  mode: "off",
  lagMs: null,
  set: (i, t, lag) => set((s) => ({ ticks: { ...s.ticks, [i]: t }, lagMs: lag ?? s.lagMs })),
  setMode: (mode) => set({ mode }),
}));

let users = 0;
let es: EventSource | null = null;
let pollId: ReturnType<typeof setInterval> | null = null;

function startPoll() {
  if (pollId) return;
  useLive.getState().setMode("poll");
  const load = async () => {
    if (document.visibilityState !== "visible") return;
    try {
      const r = await fetch("/api/live", { cache: "no-store" });
      const j = await r.json();
      for (const [k, v] of Object.entries((j.ticks ?? {}) as Record<string, { p: number; t: string }>)) {
        const t = new Date(v.t).getTime();
        const cur = useLive.getState().ticks[k];
        if (!cur || cur.t !== t || cur.p !== v.p) useLive.getState().set(k, { p: v.p, t, at: Date.now() }, null);
      }
    } catch {
      /* offline */
    }
  };
  load();
  pollId = setInterval(load, 1500);
}

function start() {
  if (es || typeof EventSource === "undefined") return startPoll();
  let opened = false;
  es = new EventSource("/api/live/stream");
  es.onopen = () => {
    opened = true;
    useLive.getState().setMode("stream");
  };
  es.onmessage = (ev) => {
    try {
      const m = JSON.parse(ev.data) as { i: string; p: number; t: number; rx?: number };
      useLive.getState().set(m.i, { p: m.p, t: m.t, rx: m.rx, at: Date.now() }, m.rx ? Math.max(Date.now() - m.rx, 0) : null);
    } catch {
      /* ignore */
    }
  };
  es.onerror = () => {
    // 503 (hosted / engine stopped) closes the source for good → poll; a dropped stream reconnects by itself
    if (!opened || es?.readyState === EventSource.CLOSED) {
      es?.close();
      es = null;
      startPoll();
      // retry the stream every 30 s in case the engine comes back
      setTimeout(() => {
        if (users > 0 && !es) {
          if (pollId) clearInterval(pollId);
          pollId = null;
          start();
        }
      }, 30_000);
    }
  };
}

function stop() {
  es?.close();
  es = null;
  if (pollId) clearInterval(pollId);
  pollId = null;
  useLive.getState().setMode("off");
}

/** Subscribe the page to live ticks; returns the latest tick for `instrument` (or all ticks). */
export function useLiveTicks() {
  useEffect(() => {
    users += 1;
    if (users === 1) start();
    return () => {
      users -= 1;
      if (users === 0) stop();
    };
  }, []);
  return useLive();
}
