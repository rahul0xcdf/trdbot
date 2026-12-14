"use client";
/**
 * The terminal chart — lightweight-charts v5 drawing ONLY what the engine published (state.instruments[k]):
 * candles per timeframe, session VWAP (with its basis), EMA 9/20/50/200 + Supertrend series, buyer / seller
 * zones, previous-day / week levels, POC / VAH / VAL, opening range, liquidity pools, BOS / CHoCH markers,
 * the active setup (entry / stop / T1 / T2) and paper fills, plus the session volume profile on the right.
 * Times are shown in IST. Nothing here computes a level or signal.
 */
import {
  CandlestickSeries,
  createChart,
  createSeriesMarkers,
  HistogramSeries,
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
import { useEffect, useRef } from "react";
import type { Any } from "@/lib/term-data";

const SHIFT = 19800; // display IST on a UTC time scale
const C = { up: "#4fbf7f", down: "#e5604f", warn: "#e0a95b", info: "#7fa7d9", dim: "#8a8a85", violet: "#b48ee0", ink: "#e4e4df" };
const T = (unix: number) => (unix + SHIFT) as UTCTimestamp;
const iso = (s: string) => Math.floor(new Date(s).getTime() / 1000);

type Band = { lo: number; hi: number; fill: string; text: string; label: string };

/** Canvas primitive: horizontal bands (zones) across the pane, and the volume profile at the right edge. */
class Overlay {
  series: ISeriesApi<"Candlestick"> | null = null;
  req: (() => void) | null = null;
  bands: Band[] = [];
  profile: { bins: [number, number][]; step: number; poc: number | null } | null = null;
  attached(p: { series: ISeriesApi<"Candlestick">; requestUpdate: () => void }) {
    this.series = p.series;
    this.req = p.requestUpdate;
  }
  detached() {
    this.series = null;
  }
  update(bands: Band[], profile: Overlay["profile"]) {
    this.bands = bands;
    this.profile = profile;
    this.req?.();
  }
  paneViews() {
    return [
      {
        zOrder: () => "bottom" as const,
        renderer: () => ({
          draw: (target: Any) =>
            target.useBitmapCoordinateSpace((s: Any) => {
              const ctx: CanvasRenderingContext2D = s.context;
              const vr = s.verticalPixelRatio;
              const hr = s.horizontalPixelRatio;
              const ser = this.series;
              if (!ser) return;
              for (const b of this.bands) {
                const y1 = ser.priceToCoordinate(b.hi);
                const y2 = ser.priceToCoordinate(b.lo);
                if (y1 == null || y2 == null) continue;
                ctx.fillStyle = b.fill;
                ctx.fillRect(0, y1 * vr, s.bitmapSize.width, Math.max((y2 - y1) * vr, 1));
                ctx.fillStyle = b.text;
                ctx.font = `${10 * vr}px ui-monospace, Menlo, monospace`;
                ctx.fillText(b.label, 6 * hr, (y1 - 3) * vr);
              }
              const p = this.profile;
              if (p && p.bins.length) {
                const maxv = Math.max(...p.bins.map((x) => x[1])) || 1;
                const W = s.bitmapSize.width * 0.14;
                for (const [price, v] of p.bins) {
                  const ya = ser.priceToCoordinate(price + p.step);
                  const yb = ser.priceToCoordinate(price);
                  if (ya == null || yb == null) continue;
                  const w = (v / maxv) * W;
                  ctx.fillStyle = p.poc != null && Math.abs(price + p.step / 2 - p.poc) < p.step ? "rgba(180,142,224,0.55)" : "rgba(138,138,133,0.28)";
                  ctx.fillRect(s.bitmapSize.width - w, ya * vr, w, Math.max((yb - ya) * vr - 1, 1));
                }
              }
            }),
        }),
      },
    ];
  }
}

export function TermChart({ inst, tf, layers, signal, positions, height = 520 }: { inst: Any; tf: string; layers: Record<string, boolean>; signal?: Any; positions?: Any[]; height?: number }) {
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const candles = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volume = useRef<ISeriesApi<"Histogram"> | null>(null);
  const lines = useRef<ISeriesApi<"Line">[]>([]);
  const plines = useRef<IPriceLine[]>([]);
  const markers = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const overlay = useRef<Overlay | null>(null);

  useEffect(() => {
    if (!box.current) return;
    const c = createChart(box.current, {
      height,
      layout: { background: { color: "#0b0b0b" }, textColor: C.dim, fontSize: 11, fontFamily: "ui-monospace, Menlo, monospace" },
      grid: { vertLines: { color: "#161616" }, horzLines: { color: "#161616" } },
      rightPriceScale: { borderColor: "#2a2a2a" },
      timeScale: { borderColor: "#2a2a2a", timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
      autoSize: true,
    });
    const cs = c.addSeries(CandlestickSeries, { upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down });
    const ov = new Overlay();
    cs.attachPrimitive(ov as Any);
    chart.current = c;
    candles.current = cs;
    overlay.current = ov;
    markers.current = createSeriesMarkers(cs, []);
    return () => {
      c.remove();
      chart.current = null;
      candles.current = null;
      volume.current = null;
      lines.current = [];
      plines.current = [];
    };
  }, [height]);

  useEffect(() => {
    const c = chart.current;
    const cs = candles.current;
    if (!c || !cs || !inst) return;
    const bars: number[][] = inst.candles?.[tf] ?? [];
    cs.setData(bars.map((b) => ({ time: T(b[0]), open: b[1], high: b[2], low: b[3], close: b[4] })));
    // volume: real traded volume only
    const vols = bars.filter((b) => b[5] != null);
    if (vols.length && !volume.current) {
      volume.current = c.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
      c.priceScale("vol").applyOptions({ scaleMargins: { top: 0.85, bottom: 0 } });
    }
    volume.current?.setData(vols.map((b) => ({ time: T(b[0]), value: b[5], color: b[4] >= b[1] ? "rgba(79,191,127,0.4)" : "rgba(229,96,79,0.4)" })));
    // lines
    lines.current.forEach((l) => c.removeSeries(l));
    lines.current = [];
    const addLine = (pts: number[][], color: string, width = 1, style: LineStyle = LineStyle.Solid) => {
      if (!pts.length) return;
      const s = c.addSeries(LineSeries, { color, lineWidth: width as 1, lineStyle: style, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false });
      s.setData(pts.filter((p) => p[1] != null).map((p) => ({ time: T(p[0]), value: p[1] })));
      lines.current.push(s);
    };
    if (layers.vwap && tf === "5m") addLine(inst.vwap ?? [], C.warn, 2);
    const ser = inst.indicators?.[tf]?.series;
    if (layers.ema && ser) {
      addLine(ser.ema9 ?? [], "#5f8fbf");
      addLine(ser.ema20 ?? [], "#7fa7d9");
      addLine(ser.ema50 ?? [], "#b48ee0");
      addLine(ser.ema200 ?? [], "#8a8a85", 1, LineStyle.Dashed);
      addLine((ser.supertrend ?? []).map((p: number[]) => [p[0], p[1]]), "#3f3f3a", 1, LineStyle.Dotted);
    }
    // price lines
    plines.current.forEach((p) => cs.removePriceLine(p));
    plines.current = [];
    const pl = (price: number | null | undefined, title: string, color: string, style: LineStyle = LineStyle.Dashed, width = 1) => {
      if (price == null) return;
      plines.current.push(cs.createPriceLine({ price, color, lineWidth: width as 1, lineStyle: style, axisLabelVisible: true, title }));
    };
    const lv = inst.levels ?? {};
    if (layers.levels) {
      pl(lv.pdh, "PDH", C.ink, LineStyle.Dotted);
      pl(lv.pdl, "PDL", C.ink, LineStyle.Dotted);
      pl(lv.pwh, "PWH", C.info, LineStyle.Dotted);
      pl(lv.pwl, "PWL", C.info, LineStyle.Dotted);
      pl(lv.poc, "POC", C.violet, LineStyle.Solid);
      pl(lv.vah, "VAH", C.violet);
      pl(lv.val, "VAL", C.violet);
      if (tf === "5m" || tf === "15m") {
        pl(lv.or_high, "OR H", C.dim, LineStyle.SparseDotted);
        pl(lv.or_low, "OR L", C.dim, LineStyle.SparseDotted);
      }
    }
    if (layers.liquidity) {
      for (const p of (inst.liquidity?.buy_side ?? []).slice(0, 3)) pl(p.price, `BSL ${p.kind}`, "rgba(229,96,79,0.7)", LineStyle.SparseDotted);
      for (const p of (inst.liquidity?.sell_side ?? []).slice(0, 3)) pl(p.price, `SSL ${p.kind}`, "rgba(79,191,127,0.7)", LineStyle.SparseDotted);
    }
    if (layers.setup && signal) {
      const g = signal.direction === "BULLISH";
      pl(signal.entry, "ENTRY", C.ink, LineStyle.Solid, 2);
      pl(signal.stop_loss?.price, "STOP", C.down, LineStyle.Solid, 2);
      pl(signal.targets?.[0]?.price, "T1", C.up, LineStyle.Dashed, 2);
      pl(signal.targets?.[1]?.price, "T2", C.up, LineStyle.Dotted, 1);
      void g;
    }
    // zones + profile overlay
    const bands: Band[] = [];
    if (layers.zones) {
      for (const z of inst.zones?.support ?? []) bands.push({ lo: z.lo, hi: z.hi, fill: "rgba(79,191,127,0.10)", text: "rgba(79,191,127,0.9)", label: `BUYER ${Math.round(z.lo)}–${Math.round(z.hi)} · ${z.grade} ${z.score}` });
      for (const z of inst.zones?.resistance ?? []) bands.push({ lo: z.lo, hi: z.hi, fill: "rgba(229,96,79,0.10)", text: "rgba(229,96,79,0.9)", label: `SELLER ${Math.round(z.lo)}–${Math.round(z.hi)} · ${z.grade} ${z.score}` });
    }
    if (layers.setup && signal?.entry_zone?.lo != null) {
      bands.push({ lo: signal.entry_zone.lo, hi: signal.entry_zone.hi, fill: "rgba(224,169,91,0.16)", text: C.warn, label: `SETUP ZONE · ${signal.strategy}` });
    }
    const prof = (tf === "5m" || tf === "15m" ? inst.profile?.session : inst.profile?.composite) ?? inst.profile?.previous;
    overlay.current?.update(bands, layers.profile && prof?.bins?.length ? { bins: prof.bins, step: prof.step, poc: prof.poc } : null);
    // markers: BOS / CHoCH, liquidity events, paper fills
    const times = bars.map((b) => b[0]);
    const snap = (u: number) => {
      let lo = 0;
      let hi = times.length - 1;
      if (hi < 0 || u < times[0]) return null;
      while (lo < hi) {
        const m = (lo + hi + 1) >> 1;
        if (times[m] <= u) lo = m;
        else hi = m - 1;
      }
      return times[lo];
    };
    const mk: SeriesMarker<Time>[] = [];
    if (layers.structure) {
      for (const e of inst.structure?.[tf]?.events ?? []) {
        const t = snap(iso(e.t));
        if (t == null) continue;
        mk.push({ time: T(t), position: e.dir === "up" ? "belowBar" : "aboveBar", color: e.kind === "CHoCH" ? C.warn : e.dir === "up" ? C.up : C.down, shape: e.dir === "up" ? "arrowUp" : "arrowDown", text: e.kind });
      }
      if (tf === "5m" || tf === "15m")
        for (const e of (inst.liquidity?.events ?? []).slice(-8)) {
          const t = snap(iso(e.t));
          if (t == null) continue;
          mk.push({ time: T(t), position: e.side === "buy_side" ? "aboveBar" : "belowBar", color: C.warn, shape: "circle", text: e.event === "sweep" ? "sweep" : e.event.replace("_", " ") });
        }
    }
    if (layers.fills)
      for (const p of positions ?? []) {
        if (p.instrument !== inst.instrument) continue;
        const t0 = snap(iso(p.opened_at));
        if (t0 != null) mk.push({ time: T(t0), position: "belowBar", color: C.info, shape: "arrowUp", text: `BUY ${p.kind} ${p.entry_premium}` });
        for (const x of p.exits ?? []) {
          const t1 = snap(iso(x.t));
          if (t1 != null) mk.push({ time: T(t1), position: "aboveBar", color: C.info, shape: "arrowDown", text: `SELL ${x.premium} ${x.reason}` });
        }
      }
    mk.sort((a, b) => (a.time as number) - (b.time as number));
    markers.current?.setMarkers(mk);
  }, [inst, tf, layers, signal, positions]);

  return <div ref={box} className="w-full" style={{ height }} />;
}
