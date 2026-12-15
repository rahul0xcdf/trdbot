"use client";
/**
 * The clean chart: candles + ONLY what a price-action trader reads.
 *   · support / resistance (the engine's plan levels R1–R3 / S1–S3, from 4H/1H/30m swings)
 *   · trend lines of the selected timeframe (rising through higher lows, falling through lower highs)
 *   · swing labels HH / HL / LH / LL
 *   · the engine's trades: entry ▲/▼, exit ●, and the entry / stop / target lines for as long as each
 *     trade was open (an open trade's lines run to the live price)
 * The last candle moves with every live tick. Everything is drawn from the engine's published state —
 * the browser computes no level, line or signal. Times are IST.
 */
import {
  CandlestickSeries,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  LineSeries,
  LineStyle,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useMemo, useRef } from "react";
import type { Any } from "@/lib/term-data";

const SHIFT = 19800; // show IST on a UTC time scale
const TERM = { up: "#4fbf7f", down: "#e5604f", warn: "#e0a95b", info: "#7fa7d9", dim: "#8a8a85", ink: "#e4e4df", sup: "#3fae74", res: "#d9584a", bg: "#0b0b0b", grid: "#141414" };
const CLASSIC = { up: "#9cc29a", down: "#e58c7a", warn: "#e0a95b", info: "#a9b8c9", dim: "#8b8b88", ink: "#efefeb", sup: "#8fbf8c", res: "#e0826f", bg: "#111110", grid: "#1a1a19" };
let C = TERM;
const TF_SEC: Record<string, number> = { "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400 };
const T = (unix: number) => (unix + SHIFT) as UTCTimestamp;
const iso = (s: string) => Math.floor(new Date(s).getTime() / 1000);

export type ChartLayers = { levels: boolean; trend: boolean; swings: boolean; trades: boolean; plan: boolean };
export const DEFAULT_LAYERS: ChartLayers = { levels: true, trend: true, swings: true, trades: true, plan: true };

type Bar = [number, number, number, number, number, number | null];

/** The open time of the bar that contains unix second `x` (last bar with open ≤ x). */
function barAt(times: number[], x: number): number | null {
  let lo = 0;
  let hi = times.length - 1;
  if (hi < 0 || x < times[0]) return null;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (times[mid] <= x) lo = mid;
    else hi = mid - 1;
  }
  return times[lo];
}

/** Session-anchored open time of the bar a tick at unix second `x` falls into (09:15 IST anchor). */
function bucket(x: number, tf: string): number {
  const ist = x + SHIFT;
  const day = Math.floor(ist / 86400) * 86400;
  const open = day + 9 * 3600 + 15 * 60;
  if (tf === "1d") return day - SHIFT;
  if (tf === "4h") return (ist < day + 13 * 3600 + 15 * 60 ? open : day + 13 * 3600 + 15 * 60) - SHIFT;
  const step = TF_SEC[tf] ?? 300;
  return open + Math.floor((ist - open) / step) * step - SHIFT;
}

export function PlanChart({
  inst,
  tf,
  layers = DEFAULT_LAYERS,
  trades = [],
  live,
  height = 560,
  variant = "term",
}: {
  inst: Any;
  tf: string;
  layers?: ChartLayers;
  trades?: Any[];
  live?: { p: number; t: number } | null;
  height?: number;
  variant?: "term" | "classic";
}) {
  C = variant === "classic" ? CLASSIC : TERM;
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const candles = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const lines = useRef<ISeriesApi<"Line">[]>([]);
  const plines = useRef<IPriceLine[]>([]);
  const markers = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const lastBar = useRef<{ time: number; open: number; high: number; low: number; close: number } | null>(null);
  const fitKey = useRef<string>("");

  const bars: Bar[] = useMemo(() => (inst?.candles?.[tf] ?? []) as Bar[], [inst, tf]);
  const times = useMemo(() => bars.map((b) => b[0]), [bars]);

  // chart + candle series (once)
  useEffect(() => {
    if (!box.current) return;
    const c = createChart(box.current, {
      height,
      layout: { background: { color: C.bg }, textColor: C.dim, fontSize: 11, fontFamily: "ui-monospace, Menlo, monospace" },
      grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
      rightPriceScale: { borderColor: "#2a2a2a", scaleMargins: { top: 0.08, bottom: 0.08 } },
      timeScale: { borderColor: "#2a2a2a", timeVisible: true, secondsVisible: false, rightOffset: 6 },
      crosshair: { mode: 0 },
      autoSize: true,
    });
    const cs = c.addSeries(CandlestickSeries, {
      upColor: C.up,
      downColor: C.down,
      borderVisible: false,
      wickUpColor: C.up,
      wickDownColor: C.down,
      priceLineColor: C.warn,
      priceLineStyle: LineStyle.Dotted,
    });
    chart.current = c;
    candles.current = cs;
    markers.current = createSeriesMarkers(cs, []);
    return () => {
      c.remove();
      chart.current = null;
      candles.current = null;
      markers.current = null;
      lines.current = [];
      plines.current = [];
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [height, variant]);

  // candles + drawings (whenever the engine publishes or the timeframe / layers change)
  useEffect(() => {
    const c = chart.current;
    const cs = candles.current;
    if (!c || !cs) return;
    const data = bars.map(([t, o, h, l, cl]) => ({ time: T(t), open: o, high: h, low: l, close: cl }));
    cs.setData(data);
    lastBar.current = data.length ? { ...data[data.length - 1], time: bars[bars.length - 1][0] } : null;
    for (const s of lines.current) c.removeSeries(s);
    lines.current = [];
    for (const p of plines.current) cs.removePriceLine(p);
    plines.current = [];
    const mk: SeriesMarker<Time>[] = [];
    const t0 = times[0] ?? 0;
    const tN = times[times.length - 1] ?? 0;
    const seg = (pts: { t: number; v: number }[], color: string, style: LineStyle, width: 1 | 2 | 3 = 1, title = "") => {
      const xs = pts.filter((p) => p.t >= t0 && p.t <= tN + (TF_SEC[tf] ?? 300)).sort((a, b) => a.t - b.t);
      const uniq = xs.filter((p, i) => i === 0 || p.t !== xs[i - 1].t);
      if (uniq.length < 2) return;
      const s = c.addSeries(LineSeries, { color, lineWidth: width, lineStyle: style, priceLineVisible: false, lastValueVisible: !!title, title, crosshairMarkerVisible: false });
      s.setData(uniq.map((p) => ({ time: T(p.t), value: p.v })));
      lines.current.push(s);
    };
    // the forming bar: closed 5-min candles after the last closed bar of this timeframe
    const step = TF_SEC[tf] ?? 300;
    if (data.length && tf !== "5m" && tf !== "1d") {
      const lastT = bars[bars.length - 1][0];
      const b5 = ((inst?.candles?.["5m"] ?? []) as Bar[]).filter((b) => b[0] >= lastT + (tf === "4h" ? 0 : step) && bucket(b[0], tf) > lastT);
      if (b5.length) {
        const f = { time: bucket(b5[0][0], tf), open: b5[0][1], high: Math.max(...b5.map((b) => b[2])), low: Math.min(...b5.map((b) => b[3])), close: b5[b5.length - 1][4] };
        if (f.time > lastT) {
          cs.update({ ...f, time: T(f.time) });
          lastBar.current = f;
        }
      }
    }
    const plan = inst?.plan ?? {};
    // 1. support / resistance (plan levels); ★ marks the level whose break / rejection is the with-trend trigger
    if (layers.levels) {
      const star = new Map<number, string>();
      if (layers.plan) {
        for (const sc of ((plan.scenarios ?? []) as Any[]).filter((x) => x.ok && x.with_bias).slice(0, 2)) {
          star.set(Math.round(sc.trigger), `${star.get(Math.round(sc.trigger)) ?? ""} ★${sc.option} ${sc.kind}`);
        }
      }
      for (const lv of (plan.levels ?? []) as Any[]) {
        const res = lv.role === "R";
        plines.current.push(
          cs.createPriceLine({
            price: lv.price,
            color: res ? C.res : C.sup,
            lineWidth: lv.score >= 6 ? 2 : 1,
            lineStyle: lv.score >= 6 ? LineStyle.Solid : LineStyle.Dashed,
            axisLabelVisible: true,
            title: `${lv.name} ${Math.round(lv.price).toLocaleString("en-IN")}${star.get(Math.round(lv.price)) ?? ""}`,
          }),
        );
      }
    }
    const cm = inst?.chart?.[tf] ?? {};
    // 3. trend lines of this timeframe
    if (layers.trend) {
      for (const tl of (cm.trendlines ?? []) as Any[]) {
        const col = tl.side === "support" ? C.sup : C.res;
        seg(
          [
            { t: iso(tl.p1.t), v: tl.p1.price },
            { t: iso(tl.p2.t), v: tl.p2.price },
            { t: iso(tl.end.t), v: tl.end.price },
          ],
          tl.broken ? C.dim : col,
          tl.broken ? LineStyle.Dashed : LineStyle.Solid,
          tl.broken ? 1 : 2,
        );
      }
    }
    // 4. swing labels
    if (layers.swings) {
      for (const sw of (cm.swings ?? []) as Any[]) {
        const t = barAt(times, iso(sw.t));
        if (t == null || !sw.label) continue;
        const hi = sw.kind === "H";
        const good = sw.label === "HH" || sw.label === "HL";
        const bad = sw.label === "LH" || sw.label === "LL";
        mk.push({ time: T(t), position: hi ? "aboveBar" : "belowBar", shape: "circle", size: 0.1, color: good ? C.up : bad ? C.down : C.dim, text: sw.label });
      }
    }
    // 5. trades: entry/exit markers + their levels for the time they were open
    if (layers.trades) {
      for (const p of trades) {
        if (!p?.opened_at) continue;
        const long = p.direction === "BULLISH";
        const tIn = iso(p.opened_at);
        const tOut = p.closed_at ? iso(p.closed_at) : null;
        const bIn = barAt(times, tIn);
        if (bIn == null) continue;
        const end = tOut ?? Math.max(tN, tIn);
        const bOut = barAt(times, end) ?? tN;
        mk.push({
          time: T(bIn),
          position: long ? "belowBar" : "aboveBar",
          shape: long ? "arrowUp" : "arrowDown",
          color: long ? C.up : C.down,
          text: `${long ? "BUY CE" : "BUY PE"} ${Math.round(p.entry_spot)}`,
        });
        const span = (v: number | null | undefined, col: string, st: LineStyle, title: string) =>
          v != null ? seg([{ t: bIn, v }, { t: Math.max(bOut, bIn + (TF_SEC[tf] ?? 300)), v }], col, st, 1, p.status === "open" ? title : "") : null;
        span(p.entry_spot, C.info, LineStyle.Solid, "entry");
        span(p.initial_stop ?? p.stop_spot, C.down, LineStyle.Dashed, "SL");
        span(p.target_spot, C.up, LineStyle.Dashed, "T1");
        if (p.target2_spot) span(p.target2_spot, C.up, LineStyle.Dotted, "T2");
        if (tOut != null) {
          const net = Number(p.net ?? p.realized ?? 0);
          mk.push({
            time: T(bOut),
            position: long ? "aboveBar" : "belowBar",
            shape: "circle",
            color: net >= 0 ? C.up : C.down,
            text: `exit ${p.exit_reason ?? ""} ${p.exit_spot ? Math.round(p.exit_spot) : ""} ${net >= 0 ? "+" : "−"}₹${Math.abs(Math.round(net)).toLocaleString("en-IN")}`,
          });
        }
      }
    }
    mk.sort((a, b) => (a.time as number) - (b.time as number));
    markers.current?.setMarkers(mk);
    const key = `${inst?.instrument}|${tf}`;
    if (fitKey.current !== key && data.length) {
      fitKey.current = key;
      const n = data.length;
      const show = tf === "4h" ? 90 : tf === "1h" ? 120 : tf === "30m" ? 130 : tf === "15m" ? 150 : 160;
      c.timeScale().setVisibleLogicalRange({ from: Math.max(n - show, 0), to: n + 6 });
    }
  }, [bars, times, inst, tf, layers, trades]);

  // live ticks: move the forming candle (or start the next one) on every tick
  useEffect(() => {
    const cs = candles.current;
    const lb = lastBar.current;
    if (!cs || !lb || !live || !Number.isFinite(live.p)) return;
    const x = Math.floor(live.t / 1000);
    const mod = (((x + SHIFT) % 86400) + 86400) % 86400;
    if (mod < 9 * 3600 + 15 * 60 || mod >= 15 * 3600 + 30 * 60) return; // Groww keeps sending the index value after the close
    const b = bucket(x, tf);
    if (b < lb.time) return;
    if (b === lb.time) {
      lb.high = Math.max(lb.high, live.p);
      lb.low = Math.min(lb.low, live.p);
      lb.close = live.p;
    } else {
      lastBar.current = { time: b, open: live.p, high: live.p, low: live.p, close: live.p };
    }
    const cur = lastBar.current!;
    cs.update({ time: T(cur.time), open: cur.open, high: cur.high, low: cur.low, close: cur.close });
  }, [live, tf]);

  return <div ref={box} style={{ height }} className="w-full" />;
}
