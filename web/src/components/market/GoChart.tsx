"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { createDatafeed, gcSymbol, GC_KEY, loadGoCharting, type Datafeed, type GcChart, type GcExec, type GcMark } from "@/lib/gocharting";
import { resolveInstrument } from "@/lib/instruments";
import { num } from "@/lib/format";
import type { Level } from "@/lib/derive";
import type { Replan } from "@/lib/desk-types";
import { Tag } from "../ui";

/**
 * Live GoCharting chart (https://gocharting.com/sdk/docs): full drawing tools,
 * 100+ indicators, every timeframe from 1m to 1W, bars refreshed every 15 s
 * while NSE is open. On top it draws only what the engine published — the plan
 * levels, the live re-plan, BOS / CHoCH marks and the engine's paper fills.
 */

const ROLE: Record<Level["role"], { color: string; width: number; dash: string }> = {
  trigger: { color: "rgba(224, 169, 91, 1)", width: 2, dash: "Solid" },
  stop: { color: "rgba(229, 140, 122, 1)", width: 1, dash: "Solid" },
  target: { color: "rgba(156, 194, 154, 1)", width: 1, dash: "Solid" },
  zone: { color: "rgba(139, 139, 136, 0.55)", width: 1, dash: "Dash" },
};

function label(l: Level): string {
  if (l.role === "zone") return l.names[0] ?? l.label;
  const s = l.side === "bull" ? "Bull" : "Bear";
  if (l.role === "trigger") return `${s} trigger ${num(l.price, 0)}`;
  if (l.role === "stop") return `${s} SL ${num(l.price, 0)}`;
  return `${l.label.replace(/^(Bull|Bear) /, `${s} `)} ${num(l.price, 0)}`;
}

/** BOS / CHoCH / first break as chart marks (engine times are 15-min candle CLOSE times). */
function marksOf(rp: Replan | null | undefined): GcMark[] {
  if (!rp) return [];
  return rp.events.map((e, i) => ({
    id: `ev${i}`,
    time: Math.floor(Date.parse(e.t) / 1000) - 300,
    color: e.kind === "CHoCH" ? "#e0a95b" : e.dir === "up" ? "#9cc29a" : "#e58c7a",
    label: e.kind === "CHoCH" ? "C" : "B",
    labelFontColor: "#141413",
    minSize: 18,
    text: [
      `${e.kind === "break" ? "First break" : e.kind} ${e.dir === "up" ? "↑" : "↓"} ${num(e.level, 0)}`,
      e.kind === "CHoCH" ? "Change of character — the plan flips side" : "15-min close beyond structure",
    ],
  }));
}

/** A labelled horizontal line from another layer (volume profile, liquidity, OI walls). */
export interface ChartLine {
  price: number;
  text: string;
  color: string;
  width?: number;
  dash?: "Solid" | "Dash" | "ShortDash";
}

export function GoChart({
  instrumentKey,
  levels = [],
  extra = [],
  replan,
  height = 620,
  onFail,
}: {
  instrumentKey: string;
  /** engine levels in force now (the live re-plan's ladder, else the 8:45 plan) */
  levels?: Level[];
  /** volume-profile / liquidity lines drawn under the engine's levels */
  extra?: ChartLine[];
  replan?: Replan | null;
  height?: number;
  /** the SDK could not load — the caller shows the simple chart instead */
  onFail?: (why: string) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<GcChart | null>(null);
  const feed = useRef<Datafeed | null>(null);
  const shapes = useRef<string[]>([]);
  const execs = useRef<GcExec[]>([]);
  const [ready, setReady] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const inst = resolveInstrument(instrumentKey);
  const failRef = useRef(onFail);
  failRef.current = onFail;

  // Mount one chart per instrument
  useEffect(() => {
    let dead = false;
    const id = `gc-${Math.random().toString(36).slice(2, 9)}`;
    if (box.current) box.current.id = id;
    const df = createDatafeed();
    feed.current = df;
    loadGoCharting()
      .then((sdk) => {
        if (dead || !box.current) return;
        const c = sdk.createChart(`#${id}`, {
          symbol: gcSymbol(inst),
          interval: inst.group === "india" || inst.group === "stock" ? "5m" : "1D",
          datafeed: df,
          licenseKey: GC_KEY,
          theme: "dark",
          autosize: true,
          autoSave: false,
          disableCompare: true,
          timezone: "Asia/Kolkata",
          // onReady fires before the SDK's store exists; drawing then throws "root store unavailable"
          onReady: () => {
            let tries = 0;
            const probe = () => {
              if (dead || !chart.current) return;
              try {
                chart.current.activeChart().getAllStudies();
                setReady(true);
              } catch {
                if (++tries < 60) setTimeout(probe, 250);
              }
            };
            probe();
          },
          onError: (e: unknown) => {
            const why = typeof e === "string" ? e : ((e as Error)?.message ?? "GoCharting error");
            if (!dead) {
              setErr(why);
              failRef.current?.(why);
            }
          },
        });
        chart.current = c;
      })
      .catch((e: Error) => {
        if (dead) return;
        setErr(e.message);
        failRef.current?.(e.message);
      });
    return () => {
      dead = true;
      setReady(false);
      shapes.current = [];
      execs.current = [];
      try {
        if (chart.current && !chart.current.isDestroyed()) chart.current.destroy();
      } catch {
        /* already gone */
      }
      chart.current = null;
      df.destroy();
      feed.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instrumentKey]);

  // EMA 20 + VWAP once the chart is up (VWAP only where there is volume: stocks, and the
  // indices that carry their ETF's volume). Options replace a study's defaults wholesale,
  // so every input is passed.
  useEffect(() => {
    const c = chart.current;
    if (!ready || !c) return;
    try {
      const api = c.activeChart();
      const have = new Set(api.getAllStudies().map((s) => s.type));
      if (!have.has("EMA")) api.addIndicator({ type: "EMA", name: "EMA", options: { windowSize: 20, sourcePath: "close" } });
      // indices carry their tracking ETF's volume (see /api/market/candles), so VWAP works there too
      if ((inst.group === "stock" || inst.proxy) && !have.has("VWAP"))
        api.addIndicator({
          type: "VWAP",
          name: "VWAP",
          options: { sourcePath: "hlc3", tz: "Asia/Kolkata", offSet: 5, isAnchored: false, start: null, anchorPeriod: "Session", showDeviations: false, multiplier1: 1, multiplier2: 2, multiplier3: 3 },
        });
    } catch (e) {
      console.warn("[GoChart] indicators", e);
    }
  }, [ready, inst.group, inst.proxy]);

  const marks = useMemo(() => marksOf(replan), [replan]);

  // Engine overlay: level lines, paper fills, structure marks
  useEffect(() => {
    const c = chart.current;
    if (!ready || !c) return;
    let api: ReturnType<GcChart["activeChart"]>;
    try {
      api = c.activeChart();
    } catch {
      return;
    }
    // the viewer switched symbol from the chart's own search: these levels belong to another instrument
    const onChart = api.symbol();
    const ours = gcSymbol(inst).split(":").pop();
    const mine = !onChart || onChart === ours || onChart.endsWith(`:${ours}`);
    shapes.current.forEach((sid) => {
      try {
        api.removeEntity(sid);
      } catch {
        /* removed by the user */
      }
    });
    shapes.current = [];
    execs.current.forEach((x) => {
      try {
        x.remove();
      } catch {
        /* gone */
      }
    });
    execs.current = [];
    if (!mine) {
      feed.current?.setMarks(inst.key, []);
      return;
    }
    const hline = (price: number, text: string, color: string, width: number, dash: string, pos: "Right" | "Left") => {
      try {
        shapes.current.push(
          api.createShape({
            type: "HORIZONTAL_LINE",
            name: "Horizontal Line",
            shape: { y: price },
            chartId: "MAIN_CHART",
            appearance: {
              strokeStyle: color,
              labelStyle: color,
              lineWidth: width,
              lineDash: dash,
              text,
              textPosition: pos,
              textYPosition: "Top",
              fontSize: 11,
              lock: true,
            },
          }),
        );
      } catch (e) {
        console.warn("[GoChart] line", price, e);
      }
    };
    // other layers first (labels on the left, so they don't sit on top of the plan's)
    extra.forEach((x) => hline(x.price, x.text, x.color, x.width ?? 1, x.dash ?? "Solid", "Left"));
    levels.forEach((l) => {
      const st = ROLE[l.role];
      hline(l.price, label(l), st.color, st.width, st.dash, "Right");
    });
    const trades = [...(replan?.trades ?? []), ...(replan?.open_trade ? [replan.open_trade] : [])];
    // the engine's paper fills: an arrow on the candle plus a small label
    const fill = (price: number, iso: string, dir: "buy" | "sell", text: string, color: string) => {
      const sec = Math.floor(Date.parse(iso) / 1000) - 300; // engine times are candle CLOSE times
      try {
        execs.current.push(api.createExecutionShape().setPrice(price).setTime(sec).setDirection(dir).setText(text));
        shapes.current.push(
          api.createShape({
            type: "TEXT",
            name: "Text",
            shape: { x: sec * 1000, y: price },
            chartId: "MAIN_CHART",
            appearance: { text, fillStyle: color, strokeStyle: color, fontSize: 11, lock: true },
          }),
        );
      } catch (e) {
        console.warn("[GoChart] fill marker", e);
      }
    };
    trades.forEach((t) => {
      const up = t.side === "bull";
      fill(t.entry, t.fill_t, up ? "buy" : "sell", `${up ? "▲ CE" : "▼ PE"} entry ${num(t.entry, 0)} · paper`, "rgba(239, 239, 235, 0.9)");
      if (t.exit != null && t.exit_t) {
        const pts = t.pts != null ? `${t.pts >= 0 ? "+" : ""}${num(t.pts, 0)} pts` : "";
        fill(t.exit, t.exit_t, up ? "sell" : "buy", `Exit ${pts} · ${t.why ?? ""}`.trim(), (t.pts ?? 0) >= 0 ? "rgba(156, 194, 154, 1)" : "rgba(229, 140, 122, 1)");
      }
    });
    feed.current?.setMarks(inst.key, marks);
    try {
      api.refreshMarks();
    } catch {
      /* marks are optional */
    }
  }, [ready, levels, extra, replan, marks, inst.key]); // inst is derived from inst.key

  return (
    <div className="flex flex-col">
      <div className="relative w-full" style={{ height }}>
        <div ref={box} className="absolute inset-0" />
        {!ready && !err ? (
          <div className="absolute inset-0 grid place-items-center text-sm text-dim">Loading the live chart…</div>
        ) : null}
        {err ? (
          <div className="absolute inset-0 grid place-items-center px-6 text-center text-sm text-ink-2">
            Live chart unavailable ({err}).
          </div>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line px-3.5 py-2 text-2xs text-dim sm:px-4">
        <span className="inline-flex items-center gap-1.5"><Swatch c="#e0a95b" />Trigger</span>
        <span className="inline-flex items-center gap-1.5"><Swatch c="#e58c7a" />Stop</span>
        <span className="inline-flex items-center gap-1.5"><Swatch c="#9cc29a" />Targets</span>
        <span className="inline-flex items-center gap-1.5"><Swatch c="#8b8b88" dash />Other levels</span>
        <span>B / C marks = 15-min break / change of character</span>
        <span className="ml-auto flex items-center gap-1.5">
          <Tag kind="raw">Yahoo Finance · refresh 15 s</Tag>
          <Tag kind="engine">levels</Tag>
        </span>
      </div>
    </div>
  );
}

function Swatch({ c, dash }: { c: string; dash?: boolean }) {
  return (
    <svg width="16" height="4" aria-hidden>
      <line x1="0" x2="16" y1="2" y2="2" stroke={c} strokeWidth="1.5" strokeDasharray={dash ? "4 3" : undefined} />
    </svg>
  );
}
