"use client";
/**
 * The desk's price-action chart: the engine's own 4H (or daily) candles with
 * everything structure.py found drawn on top — supply / demand zones as
 * shaded boxes, trendlines extended to today, support / resistance lines,
 * swing labels (HH / HL / LH / LL) and BOS / CHoCH markers, plus the 20 / 50
 * EMAs. Nothing here is computed: it only draws the engine's output.
 */
import {
  CandlestickSeries,
  ColorType,
  createChart,
  createSeriesMarkers,
  CrosshairMode,
  type IChartApi,
  type IPriceLine,
  type IPrimitivePaneRenderer,
  type IPrimitivePaneView,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type ISeriesPrimitive,
  LineSeries,
  LineStyle,
  type SeriesAttachedParameter,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useMemo, useRef, useState } from "react";
import type { TfRead, Trendline, Zone } from "@/lib/desk-types";
import { num } from "@/lib/format";
import { Segmented, clsx } from "../ui";

const IST = 19800;
const ts = (iso: string) => (Math.floor(Date.parse(iso) / 1000) + IST) as UTCTimestamp;

const C = {
  up: "#9cc29a",
  down: "#e58c7a",
  accent: "#e0a95b",
  info: "#a9b8c9",
  dim: "#8b8b88",
};

type Target = Parameters<IPrimitivePaneRenderer["draw"]>[0];

interface Overlay {
  zones: Zone[];
  lines: Trendline[];
  firstT: number;
  showZones: boolean;
  showLines: boolean;
}

/** Zones + trendlines, drawn under the candles. */
class DrawingLayer implements ISeriesPrimitive<Time> {
  private p: SeriesAttachedParameter<Time> | null = null;
  private views: IPrimitivePaneView[];
  constructor(public d: Overlay) {
    const renderer: IPrimitivePaneRenderer = { draw: (t) => this.draw(t) };
    this.views = [{ zOrder: () => "bottom", renderer: () => renderer }];
  }
  attached(p: SeriesAttachedParameter<Time>) {
    this.p = p;
  }
  detached() {
    this.p = null;
  }
  set(d: Overlay) {
    this.d = d;
    this.p?.requestUpdate();
  }
  paneViews() {
    return this.views;
  }
  private draw(target: Target) {
    const p = this.p;
    if (!p) return;
    const scale = p.chart.timeScale();
    const s = p.series;
    const xOf = (iso: string) => {
      const t = ts(iso);
      if (t < this.d.firstT) return 0;
      return scale.timeToCoordinate(t as Time);
    };
    target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
      const W = mediaSize.width;
      ctx.save();
      ctx.font = "500 10px Archivo, ui-sans-serif, system-ui";
      if (this.d.showZones) {
        for (const z of this.d.zones) {
          const x0 = Math.max(xOf(z.t) ?? 0, 0);
          const yHi = s.priceToCoordinate(z.high);
          const yLo = s.priceToCoordinate(z.low);
          if (yHi == null || yLo == null) continue;
          const demand = z.type === "demand";
          const col = demand ? "156,194,154" : "229,140,122";
          const a = z.strength === "strong" ? 0.16 : z.strength === "medium" ? 0.11 : 0.07;
          ctx.fillStyle = `rgba(${col},${a})`;
          ctx.fillRect(x0, yHi, W - x0, yLo - yHi);
          ctx.strokeStyle = `rgba(${col},0.55)`;
          ctx.lineWidth = 1;
          ctx.setLineDash(z.freshness === "fresh" ? [] : [4, 3]);
          ctx.beginPath();
          ctx.moveTo(x0, yHi);
          ctx.lineTo(W, yHi);
          ctx.moveTo(x0, yLo);
          ctx.lineTo(W, yLo);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = `rgba(${col},0.95)`;
          const label = `${demand ? "DEMAND" : "SUPPLY"} · ${z.pattern} · ${z.freshness}`;
          ctx.fillText(label, Math.min(x0 + 6, W - 150), demand ? yLo - 4 : yHi + 11);
        }
      }
      if (this.d.showLines) {
        for (const l of this.d.lines) {
          const x1 = xOf(l.p1.t);
          const x2 = xOf(l.p2.t);
          const y1 = s.priceToCoordinate(l.p1.price);
          const y2 = s.priceToCoordinate(l.p2.price);
          if (x1 == null || x2 == null || y1 == null || y2 == null || x2 === x1) continue;
          const ye = y1 + ((y2 - y1) * (W - x1)) / (x2 - x1);
          const col = l.broken ? C.dim : l.side === "support" ? C.up : C.down;
          ctx.strokeStyle = col;
          ctx.lineWidth = l.broken ? 1 : 1.5;
          ctx.setLineDash(l.broken ? [5, 4] : []);
          ctx.beginPath();
          ctx.moveTo(x1, y1);
          ctx.lineTo(W, ye);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = col;
          for (const [x, y] of [
            [x1, y1],
            [x2, y2],
          ]) {
            ctx.beginPath();
            ctx.arc(x, y, 2.5, 0, Math.PI * 2);
            ctx.fill();
          }
        }
      }
      ctx.restore();
    });
  }
}

export type Layer = "zones" | "levels" | "lines" | "swings" | "emas";
const LAYERS: { key: Layer; label: string }[] = [
  { key: "zones", label: "Supply / demand" },
  { key: "levels", label: "S / R" },
  { key: "lines", label: "Trendlines" },
  { key: "swings", label: "Swings & BOS" },
  { key: "emas", label: "EMA 20/50" },
];

export function StructureChart({ reads, height = 520 }: { reads: Partial<Record<"4H" | "1D", TfRead | null>>; height?: number }) {
  const [tf, setTf] = useState<"4H" | "1D">("4H");
  const [on, setOn] = useState<Record<Layer, boolean>>({ zones: true, levels: true, lines: true, swings: true, emas: true });
  const read = reads[tf] ?? reads["4H"] ?? null;
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const series = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const e20 = useRef<ISeriesApi<"Line"> | null>(null);
  const e50 = useRef<ISeriesApi<"Line"> | null>(null);
  const layer = useRef<DrawingLayer | null>(null);
  const markers = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const priceLines = useRef<IPriceLine[]>([]);
  const [hover, setHover] = useState<{ o: number; h: number; l: number; c: number; t: number } | null>(null);

  useEffect(() => {
    if (!box.current) return;
    const c = createChart(box.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: C.dim, fontFamily: "Archivo, ui-sans-serif, system-ui", fontSize: 11, attributionLogo: false },
      grid: { vertLines: { color: "#efefeb08" }, horzLines: { color: "#efefeb0a" } },
      rightPriceScale: { borderColor: "#efefeb14", scaleMargins: { top: 0.06, bottom: 0.06 } },
      timeScale: { borderColor: "#efefeb14", timeVisible: true, secondsVisible: false, rightOffset: 6 },
      crosshair: { mode: CrosshairMode.Normal, vertLine: { color: "#efefeb40", labelBackgroundColor: "#141413" }, horzLine: { color: "#efefeb40", labelBackgroundColor: "#141413" } },
      handleScroll: { horzTouchDrag: true, vertTouchDrag: false, mouseWheel: true, pressedMouseMove: true },
    });
    const s = c.addSeries(CandlestickSeries, {
      upColor: C.up,
      downColor: C.down,
      borderUpColor: C.up,
      borderDownColor: C.down,
      wickUpColor: "#9cc29aaa",
      wickDownColor: "#e58c7aaa",
      priceLineColor: C.accent,
    });
    e20.current = c.addSeries(LineSeries, { color: "#e0a95b99", lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    e50.current = c.addSeries(LineSeries, { color: "#a9b8c999", lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    const l = new DrawingLayer({ zones: [], lines: [], firstT: 0, showZones: true, showLines: true });
    s.attachPrimitive(l);
    markers.current = createSeriesMarkers(s, []);
    c.subscribeCrosshairMove((p) => {
      const d = p.seriesData.get(s) as { open: number; high: number; low: number; close: number } | undefined;
      setHover(d && p.time ? { o: d.open, h: d.high, l: d.low, c: d.close, t: p.time as number } : null);
    });
    chart.current = c;
    series.current = s;
    layer.current = l;
    return () => {
      c.remove();
      chart.current = null;
      series.current = null;
      layer.current = null;
      markers.current = null;
      priceLines.current = [];
    };
  }, []);

  const times = useMemo(() => new Set((read?.bars ?? []).map((b) => ts(b.t))), [read]);

  useEffect(() => {
    const s = series.current;
    if (!s || !read) return;
    s.setData(read.bars.map((b) => ({ time: ts(b.t), open: b.o, high: b.h, low: b.l, close: b.c })));
    const line = (vals: (number | null)[]) =>
      read.bars.flatMap((b, i) => (vals[i] != null ? [{ time: ts(b.t), value: vals[i] as number }] : []));
    e20.current?.setData(on.emas ? line(read.ema20) : []);
    e50.current?.setData(on.emas ? line(read.ema50) : []);
    const lines = [read.trendlines.support, read.trendlines.resistance, read.trendlines.broken_support, read.trendlines.broken_resistance].filter(
      Boolean,
    ) as Trendline[];
    layer.current?.set({ zones: read.zones, lines, firstT: read.bars.length ? ts(read.bars[0].t) : 0, showZones: on.zones, showLines: on.lines });
    // swing labels + structure breaks
    const mk: SeriesMarker<Time>[] = [];
    if (on.swings) {
      read.pivots.forEach((p) => {
        const t = ts(p.t);
        if (!times.has(t) || !p.label) return;
        mk.push({
          time: t,
          position: p.kind === "H" ? "aboveBar" : "belowBar",
          shape: "circle",
          size: 0.4,
          color: p.label === "HH" || p.label === "HL" ? C.up : p.label === "LH" || p.label === "LL" ? C.down : C.dim,
          text: p.label,
        });
      });
      read.events.forEach((e) => {
        const t = ts(e.t);
        if (!times.has(t)) return;
        mk.push({
          time: t,
          position: e.dir === "up" ? "belowBar" : "aboveBar",
          shape: e.dir === "up" ? "arrowUp" : "arrowDown",
          color: e.kind === "CHoCH" ? C.accent : e.dir === "up" ? C.up : C.down,
          text: e.kind,
        });
      });
    }
    mk.sort((a, b) => (a.time as number) - (b.time as number));
    markers.current?.setMarkers(mk);
    // horizontal support / resistance
    priceLines.current.forEach((pl) => s.removePriceLine(pl));
    priceLines.current = [];
    if (on.levels) {
      read.levels.forEach((lv) => {
        priceLines.current.push(
          s.createPriceLine({
            price: lv.price,
            color: lv.role === "support" ? "#9cc29a88" : "#e58c7a88",
            lineWidth: 1,
            lineStyle: lv.kind === "round" ? LineStyle.SparseDotted : LineStyle.Dashed,
            axisLabelVisible: true,
            title: `${lv.role === "support" ? "S" : "R"}${lv.touches > 1 ? ` ×${lv.touches}` : ""}`,
          }),
        );
      });
      if (read.trend.protected) {
        priceLines.current.push(
          s.createPriceLine({ price: read.trend.protected, color: C.accent, lineWidth: 1, lineStyle: LineStyle.LargeDashed, axisLabelVisible: true, title: "trend flips" }),
        );
      }
    }
    // Open on the recent swing structure (about 6 weeks of 4H candles); pan / zoom out for more.
    const n = read.bars.length;
    if (n > 90) chart.current?.timeScale().setVisibleLogicalRange({ from: n - 85, to: n + 4 });
    else chart.current?.timeScale().fitContent();
  }, [read, on, times]);

  const last = read?.bars.at(-1);
  const shown = hover ?? (last ? { o: last.o, h: last.h, l: last.l, c: last.c, t: ts(last.t) } : null);

  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center gap-2 px-3.5 pt-3 sm:px-4">
        <Segmented size="xs" value={tf} onChange={setTf} options={[{ value: "4H", label: "4 hour" }, { value: "1D", label: "Daily" }]} />
        <div className="flex flex-wrap gap-1.5">
          {LAYERS.map((l) => (
            <button
              key={l.key}
              onClick={() => setOn((o) => ({ ...o, [l.key]: !o[l.key] }))}
              className={clsx(
                "press rounded-full border px-2 py-0.5 text-2xs font-medium",
                on[l.key] ? "border-accent-line bg-accent-muted text-accent" : "border-line text-dim",
              )}
            >
              {l.label}
            </button>
          ))}
        </div>
      </div>
      <div className="relative" style={{ height }}>
        <div ref={box} className="absolute inset-0" />
        {shown ? (
          <div className="pointer-events-none absolute top-2 left-3.5 z-10 flex flex-wrap gap-x-3 text-2xs text-dim sm:left-4">
            <span className="num text-ink-2">{new Date((shown.t - IST) * 1000).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" })}</span>
            <span className="hidden sm:inline">O <span className="num text-ink-2">{num(shown.o, 0)}</span></span>
            <span className="hidden sm:inline">H <span className="num text-ink-2">{num(shown.h, 0)}</span></span>
            <span className="hidden sm:inline">L <span className="num text-ink-2">{num(shown.l, 0)}</span></span>
            <span>C <span className="num text-ink">{num(shown.c, 0)}</span></span>
          </div>
        ) : null}
        {!read || !read.bars.length ? (
          <div className="absolute inset-0 z-20 grid place-items-center px-6 text-center text-sm text-dim">No {tf} read published yet.</div>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line px-3.5 py-2 text-2xs text-dim sm:px-4">
        <Key swatch="bg-[#9cc29a33] border-[#9cc29a88]">Demand zone (buyers)</Key>
        <Key swatch="bg-[#e58c7a33] border-[#e58c7a88]">Supply zone (sellers)</Key>
        <Key line={C.up}>Rising trendline</Key>
        <Key line={C.down}>Falling trendline</Key>
        <Key line={C.accent} dash>Trend flips below / above</Key>
        <Key line="#e0a95b99">EMA 20</Key>
        <Key line="#a9b8c999">EMA 50</Key>
      </div>
    </div>
  );
}

function Key({ swatch, line, dash, children }: { swatch?: string; line?: string; dash?: boolean; children: React.ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      {swatch ? <span className={clsx("inline-block h-2.5 w-3.5 rounded-[3px] border", swatch)} /> : null}
      {line ? (
        <svg width="16" height="4" aria-hidden>
          <line x1="0" x2="16" y1="2" y2="2" stroke={line} strokeWidth="1.5" strokeDasharray={dash ? "4 3" : undefined} />
        </svg>
      ) : null}
      {children}
    </span>
  );
}
