"use client";
import {
  CandlestickSeries,
  ColorType,
  createChart,
  createSeriesMarkers,
  CrosshairMode,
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
import { useEffect, useMemo, useRef, useState } from "react";
import { useCandles } from "@/lib/client";
import { isoDateIST, num, pct } from "@/lib/format";
import type { Level } from "@/lib/derive";
import type { Replan, ReplanVersion } from "@/lib/desk-types";
import { Fresh, Segmented, Tag, clsx } from "../ui";

const IST = 19800; // lightweight-charts renders UTC; shift so the axis reads IST

const LINE: Record<Level["role"], { color: string; style: LineStyle; width: 1 | 2 }> = {
  trigger: { color: "#e0a95b", style: LineStyle.Solid, width: 2 },
  stop: { color: "#e58c7a", style: LineStyle.Solid, width: 1 },
  target: { color: "#9cc29a", style: LineStyle.Solid, width: 1 },
  zone: { color: "#8b8b8866", style: LineStyle.Dashed, width: 1 },
};

/** Short axis label: "Bull ▲", "Bear SL", "PDH"… (the engine's own names). */
function short(l: Level): string {
  if (l.role === "zone") return l.names[0] ?? "";
  const s = l.side === "bull" ? "Bull" : "Bear";
  if (l.role === "trigger") return `${s} trigger`;
  if (l.role === "stop") return `${s} SL`;
  return l.label.replace(/^(Bull|Bear) /, `${s} `);
}

/** Live-plan colours: same roles as the plan lines; older plans fade. */
const ROLE_COLOR = { trigger: "#e0a95b", stop: "#e58c7a", target: "#9cc29a" } as const;
const fade = (hex: string, live: boolean, weak: boolean) => hex + (live ? (weak ? "aa" : "") : weak ? "59" : "8c");
const iso2t = (iso: string) => (Math.floor(Date.parse(iso) / 1000) + IST) as UTCTimestamp;

/** Is this re-plan for the session the candles show (and has it changed the plan yet)? */
export function replanFor(replan: Replan | null | undefined, lastCandle: number | undefined): Replan | null {
  if (!replan || lastCandle == null || !replan.as_of) return null;
  return isoDateIST(replan.as_of) === isoDateIST(lastCandle * 1000) ? replan : null;
}

const drawable = (v: ReplanVersion) =>
  (v.side === "bull" || v.side === "bear") && v.trigger != null && !v.status.startsWith("closed") && v.status !== "missed";

export const TFS = ["1D", "5D", "1M", "6M", "1Y"] as const;
export type TF = (typeof TFS)[number];

export function PriceChart({
  instrumentKey,
  levels = [],
  replan,
  height = 380,
  defaultTf = "1D",
  showToolbar = true,
  className,
}: {
  instrumentKey: string;
  levels?: Level[];
  /** today's live re-plan (live desk) — drawn on the 1D chart as time-bounded plan segments + BOS / CHoCH markers */
  replan?: Replan | null;
  height?: number;
  defaultTf?: TF;
  showToolbar?: boolean;
  className?: string;
}) {
  const [tf, setTf] = useState<TF>(defaultTf);
  const [showLevels, setShowLevels] = useState(true);
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const candles = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volume = useRef<ISeriesApi<"Histogram"> | null>(null);
  const lines = useRef<IPriceLine[]>([]);
  const segs = useRef<ISeriesApi<"Line">[]>([]);
  const markers = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const [hover, setHover] = useState<{ o: number; h: number; l: number; c: number } | null>(null);
  const { data, loading, error } = useCandles(instrumentKey, tf);
  const decimals = useMemo(() => {
    const p = data?.candles.at(-1)?.close ?? 100;
    return p < 50 ? 2 : p < 2000 ? 2 : 2;
  }, [data]);

  // Create once
  useEffect(() => {
    if (!box.current) return;
    const c = createChart(box.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: "#8b8b88",
        fontFamily: "IBM Plex Mono, ui-monospace, monospace",
        fontSize: 11,
        attributionLogo: false,
      },
      grid: { vertLines: { color: "#efefeb0a" }, horzLines: { color: "#efefeb0a" } },
      rightPriceScale: { borderColor: "#efefeb14", scaleMargins: { top: 0.08, bottom: 0.2 } },
      timeScale: { borderColor: "#efefeb14", timeVisible: true, secondsVisible: false, rightOffset: 4 },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#efefeb40", labelBackgroundColor: "#141413" },
        horzLine: { color: "#efefeb40", labelBackgroundColor: "#141413" },
      },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
      handleScroll: { horzTouchDrag: true, vertTouchDrag: false, mouseWheel: true, pressedMouseMove: true },
    });
    candles.current = c.addSeries(CandlestickSeries, {
      upColor: "#9cc29a",
      downColor: "#e58c7a",
      borderUpColor: "#9cc29a",
      borderDownColor: "#e58c7a",
      wickUpColor: "#9cc29a99",
      wickDownColor: "#e58c7a99",
      priceLineColor: "#e0a95b",
      priceLineStyle: LineStyle.Solid,
    });
    volume.current = c.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    markers.current = createSeriesMarkers(candles.current, []);
    c.priceScale("vol").applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
    c.subscribeCrosshairMove((p) => {
      const d = p.seriesData.get(candles.current!) as { open: number; high: number; low: number; close: number } | undefined;
      setHover(d ? { o: d.open, h: d.high, l: d.low, c: d.close } : null);
    });
    chart.current = c;
    return () => {
      c.remove();
      chart.current = null;
      markers.current = null;
      segs.current = [];
    };
  }, []);

  // Data
  useEffect(() => {
    if (!candles.current || !volume.current) return;
    const cs = data?.candles ?? [];
    candles.current.setData(cs.map((k) => ({ time: (k.time + IST) as UTCTimestamp, open: k.open, high: k.high, low: k.low, close: k.close })));
    volume.current.setData(
      cs.map((k) => ({ time: (k.time + IST) as UTCTimestamp, value: k.volume, color: k.close >= k.open ? "#9cc29a33" : "#e58c7a33" })),
    );
    chart.current?.timeScale().fitContent();
  }, [data]);

  // Today's live re-plan, if the candles show today's session
  const live = useMemo(() => (tf === "1D" ? replanFor(replan, data?.candles.at(-1)?.time) : null), [tf, replan, data]);
  const replanned = !!live?.versions.some((v) => drawable(v) && v.source !== "8:45 plan");

  // Engine levels: price lines; with a live re-plan, each plan as a segment over the time it was in force
  useEffect(() => {
    const s = candles.current;
    const c = chart.current;
    if (!s || !c) return;
    lines.current.forEach((l) => s.removePriceLine(l));
    lines.current = [];
    segs.current.forEach((x) => c.removeSeries(x));
    segs.current = [];
    markers.current?.setMarkers([]);
    if (!showLevels) return;
    const cs = data?.candles ?? [];
    const times = cs.map((k) => (k.time + IST) as UTCTimestamp);
    if (!live || !replanned || !times.length) {
      levels.forEach((l) => {
        const st = LINE[l.role];
        lines.current.push(
          s.createPriceLine({ price: l.price, color: st.color, lineWidth: st.width, lineStyle: st.style, axisLabelVisible: l.role !== "zone", title: short(l) }),
        );
      });
      return;
    }
    // the candle that CLOSED at an engine time (engine times are candle close times)
    const snap = (iso: string | null | undefined): UTCTimestamp => {
      if (!iso) return times[times.length - 1];
      const t = iso2t(iso) - 300;
      let lo = 0;
      let hi = times.length - 1;
      if (t <= times[0]) return times[0];
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (times[mid] <= t) lo = mid;
        else hi = mid - 1;
      }
      return times[lo];
    };
    const seg = (price: number | null | undefined, from: UTCTimestamp, to: UTCTimestamp, color: string, width: 1 | 2, dashed: boolean) => {
      if (price == null) return;
      const x = c.addSeries(LineSeries, {
        color,
        lineWidth: width,
        lineStyle: dashed ? LineStyle.Dashed : LineStyle.Solid,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
        autoscaleInfoProvider: () => null,
      });
      const end = to > from ? to : ((from + 300) as UTCTimestamp);
      x.setData([
        { time: from, value: price },
        { time: end, value: price },
      ]);
      segs.current.push(x);
    };
    // other engine levels stay as faint full-width lines
    levels
      .filter((l) => l.role === "zone")
      .forEach((l) => lines.current.push(s.createPriceLine({ price: l.price, color: LINE.zone.color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title: short(l) })));
    const vs = live.versions;
    const firstLive = vs.find((v) => drawable(v) && v.source !== "8:45 plan");
    // the scheduled plan, from the open until the first structure change
    const morningEnd = snap(firstLive?.t_from);
    levels
      .filter((l) => l.role !== "zone")
      .forEach((l) => seg(l.price, times[0], morningEnd, fade(LINE[l.role].color, false, false), 1, false));
    // every re-plan over the time it was in force; the current one is bright with axis labels
    const lastDrawable = [...vs].reverse().find(drawable);
    vs.forEach((v, i) => {
      if (!drawable(v) || v.source === "8:45 plan") return;
      const cur = v === lastDrawable && !vs.slice(i + 1).some((x) => x.status.startsWith("closed") || x.status === "chop");
      const weak = v.status === "no room" || v.status === "too late";
      const from = snap(v.t_from);
      const to = cur ? times[times.length - 1] : snap(v.t_to);
      seg(v.trigger, from, to, fade(ROLE_COLOR.trigger, cur, weak), cur ? 2 : 1, weak);
      seg(v.stop, from, to, fade(ROLE_COLOR.stop, cur, weak), 1, weak);
      seg(v.t1, from, to, fade(ROLE_COLOR.target, cur, weak), 1, weak);
      seg(v.t2, from, to, fade(ROLE_COLOR.target, cur, weak), 1, true);
      if (cur) {
        const S = v.side === "bull" ? "Bull" : "Bear";
        const add = (price: number | null | undefined, role: keyof typeof ROLE_COLOR, title: string) =>
          price != null &&
          lines.current.push(s.createPriceLine({ price, color: "#00000000", lineWidth: 1, lineStyle: LineStyle.Solid, axisLabelVisible: true, axisLabelColor: ROLE_COLOR[role], axisLabelTextColor: "#141413", title }));
        add(v.trigger, "trigger", `${S} trigger · live`);
        add(v.stop, "stop", `${S} SL · live`);
        add(v.t1, "target", `${S} T1 · live`);
      }
    });
    // structure breaks + the plan's own entries / exits
    const mk: SeriesMarker<Time>[] = [];
    live.events.forEach((e) =>
      mk.push({
        time: snap(e.t),
        position: e.dir === "up" ? "belowBar" : "aboveBar",
        shape: e.dir === "up" ? "arrowUp" : "arrowDown",
        color: e.kind === "CHoCH" ? "#e0a95b" : e.dir === "up" ? "#9cc29a" : "#e58c7a",
        text: `${e.kind === "break" ? "Break" : e.kind} ${num(e.level, 0)}`,
      }),
    );
    [...live.trades, ...(live.open_trade ? [live.open_trade] : [])].forEach((t) => {
      const up = t.side === "bull";
      mk.push({ time: snap(t.fill_t), position: up ? "belowBar" : "aboveBar", shape: "circle", color: "#efefeb", text: `${up ? "CE" : "PE"} entry` });
      if (t.exit_t)
        mk.push({
          time: snap(t.exit_t),
          position: up ? "aboveBar" : "belowBar",
          shape: "square",
          color: (t.pts ?? 0) >= 0 ? "#9cc29a" : "#e58c7a",
          text: `Exit ${t.pts != null ? (t.pts >= 0 ? "+" : "") + num(t.pts, 0) : ""}`,
        });
    });
    mk.sort((a, b) => (a.time as number) - (b.time as number));
    markers.current?.setMarkers(mk);
  }, [levels, showLevels, data, live, replanned]);

  const last = data?.candles.at(-1);
  const first = data?.candles[0];
  const shown = hover ?? (last ? { o: last.open, h: last.high, l: last.low, c: last.close } : null);
  const chg = last && first ? ((last.close - first.open) / first.open) * 100 : null;

  return (
    <div className={clsx("flex flex-col", className)}>
      {showToolbar ? (
        <div className="flex flex-wrap items-center gap-2 px-3.5 pt-2.5 sm:px-4">
          <Segmented size="xs" value={tf} onChange={setTf} options={TFS.map((t) => ({ value: t, label: t }))} />
          {levels.length || replanned ? (
            <button
              onClick={() => setShowLevels((v) => !v)}
              className={clsx(
                "press rounded-full border px-2 py-0.5 text-2xs font-medium",
                showLevels ? "border-accent-line bg-accent-muted text-accent" : "border-line text-dim",
              )}
            >
              Engine levels {showLevels ? "on" : "off"}
            </button>
          ) : null}
          <div className="ml-auto flex items-center gap-2">
            <Tag kind="raw">{data?.source ?? "Yahoo Finance"}</Tag>
            <Fresh at={data?.updated} />
          </div>
        </div>
      ) : null}
      <div className="relative" style={{ height }}>
        <div ref={box} className="absolute inset-0" />
        {shown ? (
          <div className="pointer-events-none absolute top-2 left-3.5 z-10 flex flex-wrap gap-x-3 text-2xs text-dim sm:left-4">
            <span className="hidden sm:inline">O <span className="num text-ink-2">{num(shown.o, decimals)}</span></span>
            <span className="hidden sm:inline">H <span className="num text-ink-2">{num(shown.h, decimals)}</span></span>
            <span className="hidden sm:inline">L <span className="num text-ink-2">{num(shown.l, decimals)}</span></span>
            <span>C <span className="num text-ink">{num(shown.c, decimals)}</span></span>
            {!hover && chg !== null ? <span className={chg >= 0 ? "text-up" : "text-down"}>{tf} {pct(chg)}</span> : null}
          </div>
        ) : null}
        {!loading && (!data || data.candles.length === 0) ? (
          <div className="absolute inset-0 z-20 grid place-items-center bg-card/70 px-6 text-center">
            <div className="max-w-sm">
              <p className="text-sm text-ink-2">{error || data?.error ? "Live candles unavailable" : "No candles for this range yet"}</p>
              <p className="mt-1 text-xs text-dim">
                {data?.error ? `Yahoo Finance: ${data.error}. ` : ""}
                {tf === "1D" ? "Intraday bars appear once the market opens (9:15 AM IST). " : ""}
                The plan's levels are still listed in the ladder.
              </p>
            </div>
          </div>
        ) : null}
      </div>
      {(levels.length || replanned) && showLevels ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line px-3.5 py-2 text-2xs text-dim sm:px-4">
          <Legend color="#e0a95b">{replanned ? "Trigger (retest of the broken level)" : "Trigger (15-min close + retest)"}</Legend>
          <Legend color="#e58c7a">Stop</Legend>
          <Legend color="#9cc29a">Targets</Legend>
          {replanned ? <Legend color="#e0a95b" dash>No room (R:R &lt; 1:2) — no trade</Legend> : null}
          {replanned ? <span>▲▼ BOS / CHoCH on 15-min closes · faded = earlier plans</span> : null}
          {levels.some((l) => l.role === "zone") ? <Legend color="#8b8b88" dash>Other engine levels</Legend> : null}
          <span className="ml-auto"><Tag kind="engine">{replanned ? "live re-plan" : "plan levels"}</Tag></span>
        </div>
      ) : null}
    </div>
  );
}

function Legend({ color, dash, dot, children }: { color: string; dash?: boolean; dot?: boolean; children: React.ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <svg width="16" height="4" aria-hidden>
        <line x1="0" x2="16" y1="2" y2="2" stroke={color} strokeWidth="1.5" strokeDasharray={dash ? "4 3" : dot ? "1 3" : undefined} />
      </svg>
      {children}
    </span>
  );
}
