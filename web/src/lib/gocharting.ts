/**
 * GoCharting SDK (https://gocharting.com/sdk/docs) — loader, minimal types and
 * an NSE datafeed backed by this site's own /api/market/candles (Yahoo Finance).
 *
 * The SDK is not on the public npm registry, so the browser loads the official
 * UMD build from gocharting.com (window.GoChartingSDK). The demo key below is the
 * public evaluation key from GoCharting's docs; set NEXT_PUBLIC_GOCHARTING_KEY to
 * your own key for production.
 */
import { ALL, resolveInstrument, type Instrument } from "./instruments";
import { marketClock } from "./market-hours";
import type { Candle, CandleSeries } from "./types";

export const GC_KEY = process.env.NEXT_PUBLIC_GOCHARTING_KEY || "demo-550e8400-e29b-41d4-a716-446655440000";
const SRC = `https://gocharting.com/sdk/library/${GC_KEY}/index.umd.js`;

/* ── Minimal SDK types (only what this site uses) ────────────────────────── */

export interface GcBar {
  time: number; // ms
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface GcMark {
  id: string | number;
  time: number; // seconds
  color: string;
  text: string | string[];
  label: string;
  labelFontColor?: string;
  minSize?: number;
}

type Res = string | { scale: number; units: string; type?: string };

export interface GcLine {
  setPrice(p: number): GcLine;
  setText(t: string): GcLine;
  setQuantity(q: number | string): GcLine;
  setTooltip?(t: string): GcLine;
  remove(): void;
}
export interface GcExec {
  setPrice(p: number): GcExec;
  setTime(t: number): GcExec;
  setDirection(d: "buy" | "sell"): GcExec;
  setText(t: string): GcExec;
  remove(): void;
}

export interface GcChartApi {
  symbol(): string | null;
  createShape(input: Record<string, unknown>): string;
  removeEntity(id: string, chartId?: string): void;
  addIndicator(i: Record<string, unknown>): unknown;
  getAllStudies(): { id: string; type: string; chartId: string }[];
  createPositionLine(): GcLine;
  createExecutionShape(): GcExec;
  refreshMarks(): void;
  dataReady(cb: () => void): void;
}

export interface GcChart {
  destroy(): void;
  isDestroyed(): boolean;
  activeChart(): GcChartApi;
  setSymbol(s: string): void;
  setInterval(i: string): void;
  getStudiesList(): string[];
}

interface GcSdk {
  createChart(container: HTMLElement | string, config: Record<string, unknown>): GcChart;
}

declare global {
  interface Window {
    GoChartingSDK?: GcSdk;
  }
}

/* ── Loader ──────────────────────────────────────────────────────────────── */

let loading: Promise<GcSdk> | null = null;

/** Load the SDK once per page; rejects after `timeoutMs` (network blocked, key refused…). */
export function loadGoCharting(timeoutMs = 20_000): Promise<GcSdk> {
  if (typeof window === "undefined") return Promise.reject(new Error("browser only"));
  if (window.GoChartingSDK) return Promise.resolve(window.GoChartingSDK);
  if (loading) return loading;
  loading = new Promise<GcSdk>((resolve, reject) => {
    const s = document.createElement("script");
    s.src = SRC;
    s.async = true;
    const t = setTimeout(() => fail(new Error("GoCharting took too long to load")), timeoutMs);
    const fail = (e: Error) => {
      clearTimeout(t);
      loading = null;
      s.remove();
      reject(e);
    };
    s.onload = () => {
      clearTimeout(t);
      if (window.GoChartingSDK) resolve(window.GoChartingSDK);
      else fail(new Error("GoCharting loaded but did not start"));
    };
    s.onerror = () => fail(new Error("GoCharting could not be loaded"));
    document.head.appendChild(s);
  });
  return loading;
}

/* ── Symbols ─────────────────────────────────────────────────────────────── */

export const RESOLUTIONS = ["1m", "5m", "15m", "30m", "1h", "1D", "1W"] as const;

/** "NSE:INDEX:NIFTY" ↔ instrument. The SDK forbids ":" etc. inside `symbol` itself. */
export function gcSymbol(inst: Instrument): string {
  const [ex, seg] =
    inst.group === "stock" ? ["NSE", "EQUITY"] : inst.group === "india" ? (inst.key === "SENSEX" ? ["BSE", "INDEX"] : ["NSE", "INDEX"]) : ["GLOBAL", inst.group.toUpperCase()];
  return `${ex}:${seg}:${inst.key.replace(/[^A-Z0-9_&-]/g, "")}`;
}

function symbolInfo(inst: Instrument) {
  const [exchange, segment, symbol] = gcSymbol(inst).split(":");
  const indian = inst.group === "india" || inst.group === "stock";
  const zone = indian ? "Asia/Kolkata" : "UTC";
  const valid = [...RESOLUTIONS];
  const dec = inst.decimals ?? 2;
  return {
    exchange,
    segment,
    symbol,
    name: inst.name,
    asset_type: inst.group === "stock" ? "EQUITY" : "INDEX",
    source_id: inst.yahoo,
    tradeable: false,
    is_index: inst.group !== "stock",
    is_formula: false,
    delay_seconds: 0,
    data_status: "delayed_streaming",
    contract_size: 1,
    tick_size: indian ? 0.05 : 1 / 10 ** dec,
    display_tick_size: indian ? 0.05 : 1 / 10 ** dec,
    volume_size_increment: 1,
    max_tick_precision: dec,
    max_volume_precision: 0,
    quote_currency: indian ? "INR" : "USD",
    supports: { footprint: false },
    exchange_info: {
      name: exchange.toLowerCase(),
      code: exchange,
      country_cd: indian ? "IN" : "US",
      zone,
      hours: [false, true, true, true, true, true, false].map((open) => ({ open: indian ? open : true })),
      valid_intervals: valid,
    },
    ticker: symbol,
    full_name: `${exchange}:${segment}:${symbol}`,
    description: inst.name,
    type: inst.group === "stock" ? "stock" : "index",
    session: indian ? "0915-1530" : "24x7",
    timezone: zone,
    has_intraday: true,
    has_daily: true,
    supported_resolutions: valid,
  };
}

/** The SDK passes a string ("5m") or { scale, units }; our API wants "1m"…"1W". */
export function resKey(r: Res): string {
  if (typeof r === "string") {
    const s = r.trim();
    if (/^\d+$/.test(s)) return Number(s) >= 60 ? "1h" : `${s}m`; // TV-style "5" / "60"
    if (/^\d+[Hh]$/.test(s)) return "1h";
    if (/^1?[Dd]$/.test(s)) return "1D";
    if (/^1?[Ww]$/.test(s)) return "1W";
    return s;
  }
  if (r.type) return resKey(r.type);
  const u = r.units;
  if (u === "m") return `${r.scale}m`;
  if (u === "h" || u === "H") return "1h";
  if (u === "W") return "1W";
  return "1D";
}

const toBar = (c: Candle): GcBar => ({ time: c.time * 1000, open: c.open, high: c.high, low: c.low, close: c.close, volume: c.volume ?? 0 });

async function fetchBars(key: string, res: string, live: boolean): Promise<GcBar[]> {
  const r = await fetch(`/api/market/candles?key=${encodeURIComponent(key)}&res=${encodeURIComponent(res)}${live ? "&live=1" : ""}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  const j = (await r.json()) as CandleSeries;
  return (j.candles ?? []).filter((c) => c.open != null && c.close != null).map(toBar);
}

/* ── Datafeed ────────────────────────────────────────────────────────────── */

export interface Datafeed {
  /** replace the BOS / CHoCH marks for an instrument key (shown by getMarks) */
  setMarks(key: string, marks: GcMark[]): void;
  destroy(): void;
  [k: string]: unknown;
}

/**
 * Live bars: while NSE is open the latest bars are re-fetched every `pollMs`
 * and pushed to the chart (subscribeBars — complete OHLCV bars, no tick
 * aggregation). Yahoo's NSE feed can run a few minutes behind the exchange.
 */
export function createDatafeed(pollMs = 15_000): Datafeed {
  const subs = new Map<string, ReturnType<typeof setInterval>>();
  const marks = new Map<string, GcMark[]>();
  const keyOf = (si: { symbol?: string; ticker?: string }) => resolveInstrument(String(si.symbol ?? si.ticker ?? "NIFTY")).key;

  return {
    setMarks(key, m) {
      marks.set(key, m);
    },
    destroy() {
      subs.forEach((t) => clearInterval(t));
      subs.clear();
    },
    onReady(cb: (cfg: unknown) => void) {
      setTimeout(
        () =>
          cb({
            supported_resolutions: [...RESOLUTIONS],
            supports_marks: true,
            supports_timescale_marks: false,
            supports_time: false,
            supports_search: true,
            exchanges: [
              { value: "", name: "All", desc: "" },
              { value: "NSE", name: "NSE", desc: "National Stock Exchange" },
            ],
            symbols_types: [
              { name: "All", value: "" },
              { name: "Index", value: "index" },
              { name: "Stock", value: "stock" },
            ],
          }),
        0,
      );
    },
    resolveSymbol(name: string, onResolve: (s: unknown) => void, onError: (e: string) => void) {
      try {
        const last = String(name).split(":").pop() ?? "NIFTY";
        onResolve(symbolInfo(resolveInstrument(last)));
      } catch {
        onError("Symbol not found");
      }
    },
    searchSymbols(input: string, _ex: string, _type: string, cb: (r: unknown) => void) {
      const q = String(input ?? "").trim().toUpperCase();
      const hits = ALL.filter((i) => !q || i.key.includes(q) || i.name.toUpperCase().includes(q));
      // any other text is treated as an NSE stock symbol (RELIANCE, HDFCBANK, …)
      const typed = q && /^[A-Z0-9&-]{2,20}$/.test(q) && !hits.some((i) => i.key === q) ? [resolveInstrument(q)] : [];
      const items = [...hits, ...typed].slice(0, 40).map((i) => {
        const s = symbolInfo(i);
        return { symbol: s.symbol, full_name: s.full_name, description: i.name, exchange: s.exchange, ticker: s.symbol, type: s.type, key: s.full_name };
      });
      cb({ searchInProgress: false, items });
    },
    async getBars(si: { symbol?: string }, resolution: Res, period: { firstDataRequest?: boolean }) {
      // the first request returns everything Yahoo has for this interval; nothing older exists
      if (period && period.firstDataRequest === false) return { bars: [], meta: { noData: true } };
      try {
        const bars = await fetchBars(keyOf(si), resKey(resolution), false);
        return bars.length ? { bars } : { bars: [], meta: { noData: true } };
      } catch {
        return { bars: [], meta: { noData: true } };
      }
    },
    subscribeBars(si: { symbol?: string }, resolution: Res, onBar: (b: GcBar) => void, uid: string) {
      const key = keyOf(si);
      const res = resKey(resolution);
      let lastT = 0;
      const tick = async () => {
        if (marketClock().phase !== "open") return;
        try {
          const bars = await fetchBars(key, res, true);
          // re-send the last two bars: the one that just closed and the one forming
          bars.slice(-2).forEach((b) => {
            if (b.time >= lastT) {
              lastT = b.time;
              onBar(b);
            }
          });
        } catch {
          /* next poll */
        }
      };
      const old = subs.get(uid);
      if (old) clearInterval(old);
      subs.set(uid, setInterval(tick, pollMs));
    },
    unsubscribeBars(uid: string) {
      const t = subs.get(uid);
      if (t) clearInterval(t);
      subs.delete(uid);
    },
    getMarks(si: { symbol?: string }, _from: number, _to: number, cb: (m: GcMark[]) => void) {
      cb(marks.get(keyOf(si)) ?? []);
    },
  };
}
