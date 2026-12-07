/**
 * Volume and liquidity read for the chart (computed in the browser from the
 * same candles the chart shows, so it updates with live data):
 *
 *  - Volume profile: each candle's volume spread evenly over the price bins it
 *    covered (as modules/levels.value_area does). POC = busiest bin, value area
 *    = the 70% around it, HVN = high-volume nodes (peaks: price was accepted
 *    there, it tends to slow and rotate), LVN = low-volume nodes between two
 *    HVNs (price was rejected there, it tends to travel through quickly).
 *    NSE indices have no volume of their own — the candles carry the tracking
 *    ETF's volume (NIFTYBEES / BANKBEES), the engine's own proxy.
 *  - Liquidity: where stop orders rest — above untaken swing highs / equal
 *    highs and the previous day's high (buy-side), below untaken swing lows /
 *    equal lows and the previous day's low (sell-side) — plus the option
 *    writers' OI walls from the live desk.
 *
 * These are context for reading the chart, not a tested edge.
 */
import type { Candle } from "./types";
import type { ChainFlow, DeskIndex } from "./desk-types";

export interface Node {
  price: number;
  /** 0..1 against the profile's biggest bin */
  strength: number;
}

export interface VolumeProfile {
  step: number;
  poc: number;
  vah: number;
  val: number;
  hvn: Node[];
  lvn: Node[];
  total: number;
  bars: number;
}

export interface Pool {
  price: number;
  side: "buy" | "sell"; // buy-side liquidity sits above price, sell-side below
  label: string;
  strong: boolean;
}

export interface ReadLine {
  tone: "up" | "down" | "accent" | "neutral";
  text: string;
}

const NICE = [0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 25, 50, 100, 200];

/** Profile bin size: 10 pts NIFTY, 25 BANK NIFTY, ~0.04% of price otherwise. */
export function profileStep(key: string, price: number): number {
  if (key === "NIFTY" || key === "FINNIFTY") return 10;
  if (key === "BANKNIFTY") return 25;
  if (key === "SENSEX") return 25;
  const raw = price * 0.0004;
  return NICE.find((n) => n >= raw) ?? 200;
}

/** IST calendar day of a unix-seconds time. */
export const istDay = (t: number) => new Date((t + 19800) * 1000).toISOString().slice(0, 10);

export function splitSessions(candles: Candle[]): Candle[][] {
  const out: Candle[][] = [];
  let cur = "";
  for (const c of candles) {
    const d = istDay(c.time);
    if (d !== cur) {
      out.push([]);
      cur = d;
    }
    out[out.length - 1].push(c);
  }
  return out;
}

export function volumeProfile(candles: Candle[], step: number, pct = 0.7): VolumeProfile | null {
  const cs = candles.filter((c) => c.volume > 0 && c.high >= c.low);
  if (cs.length < 6 || step <= 0) return null;
  const bins = new Map<number, number>();
  for (const c of cs) {
    const a = Math.floor(c.low / step);
    const b = Math.max(a, Math.ceil(c.high / step) - 1);
    const n = b - a + 1;
    for (let k = a; k <= b; k++) bins.set(k, (bins.get(k) ?? 0) + c.volume / n);
  }
  const k0 = Math.min(...bins.keys());
  const k1 = Math.max(...bins.keys());
  const keys: number[] = [];
  const vol: number[] = [];
  for (let k = k0; k <= k1; k++) {
    keys.push(k);
    vol.push(bins.get(k) ?? 0);
  }
  const total = vol.reduce((a, b) => a + b, 0);
  if (!total) return null;
  const mid = (i: number) => (keys[i] + 0.5) * step;

  // POC + value area (expand toward the bigger neighbour until pct of the volume)
  let poc = 0;
  vol.forEach((v, i) => {
    if (v > vol[poc]) poc = i;
  });
  let lo = poc;
  let hi = poc;
  let acc = vol[poc];
  while (acc < pct * total && (lo > 0 || hi < vol.length - 1)) {
    const up = hi < vol.length - 1 ? vol[hi + 1] : -1;
    const dn = lo > 0 ? vol[lo - 1] : -1;
    if (up >= dn) acc += vol[++hi];
    else acc += vol[--lo];
  }

  // smooth (1-2-3-2-1) so single-bin noise isn't a "node"
  const W = [1, 2, 3, 2, 1];
  const sm = vol.map((_, i) => {
    let s = 0;
    let w = 0;
    W.forEach((x, j) => {
      const t = i + j - 2;
      if (t >= 0 && t < vol.length) {
        s += vol[t] * x;
        w += x;
      }
    });
    return s / w;
  });
  const max = Math.max(...sm);
  // HVN: local peak (±2 bins) carrying ≥ 45% of the biggest node; peaks closer than 3 bins merge
  let peaks: number[] = [];
  sm.forEach((v, i) => {
    if (v < 0.45 * max) return;
    for (let j = Math.max(0, i - 2); j <= Math.min(sm.length - 1, i + 2); j++) if (sm[j] > v) return;
    peaks.push(i);
  });
  peaks = peaks
    .sort((a, b) => sm[b] - sm[a])
    .filter((p, idx, arr) => arr.slice(0, idx).every((q) => Math.abs(q - p) >= 3))
    .slice(0, 4)
    .sort((a, b) => a - b);
  const hvn = peaks.map((i) => ({ price: round(mid(i), step), strength: sm[i] / max }));
  // LVN: the thinnest bin between two neighbouring HVNs, if clearly thinner than both
  const lvn: Node[] = [];
  for (let n = 0; n + 1 < peaks.length; n++) {
    let m = peaks[n] + 1;
    for (let i = peaks[n] + 1; i < peaks[n + 1]; i++) if (sm[i] < sm[m]) m = i;
    if (m < peaks[n + 1] && sm[m] <= 0.6 * Math.min(sm[peaks[n]], sm[peaks[n + 1]])) lvn.push({ price: round(mid(m), step), strength: sm[m] / max });
  }
  return {
    step,
    poc: round(mid(poc), step),
    vah: round((keys[hi] + 1) * step, step),
    val: round(keys[lo] * step, step),
    hvn,
    lvn,
    total,
    bars: cs.length,
  };
}

function round(x: number, step: number): number {
  const d = step >= 1 ? 0 : 2;
  return Number(x.toFixed(d));
}

/**
 * Resting liquidity from 15-min candles of the last few sessions: swing highs /
 * lows (2 candles each side) that no later candle has taken out, equal highs /
 * lows (two such swings within a hair) and yesterday's high / low.
 */
export function liquidityPools(bars: Candle[], daily: Candle[], price: number, step: number): Pool[] {
  const out: Pool[] = [];
  if (bars.length >= 5) {
    const k = 2;
    const highs: number[] = [];
    const lows: number[] = [];
    for (let i = k; i < bars.length - k; i++) {
      const c = bars[i];
      let isH = true;
      let isL = true;
      for (let j = i - k; j <= i + k; j++) {
        if (j === i) continue;
        if (bars[j].high >= c.high) isH = false;
        if (bars[j].low <= c.low) isL = false;
      }
      const later = bars.slice(i + 1);
      if (isH && later.every((b) => b.high < c.high)) highs.push(c.high);
      if (isL && later.every((b) => b.low > c.low)) lows.push(c.low);
    }
    const tol = Math.max(step * 1.5, price * 0.0004);
    const group = (xs: number[], side: Pool["side"]) => {
      const sorted = [...xs].sort((a, b) => a - b);
      const used = new Set<number>();
      sorted.forEach((x, i) => {
        if (used.has(i)) return;
        const same = sorted.map((y, j) => [y, j] as const).filter(([y, j]) => !used.has(j) && Math.abs(y - x) <= tol);
        same.forEach(([, j]) => used.add(j));
        const lvl = side === "buy" ? Math.max(...same.map(([y]) => y)) : Math.min(...same.map(([y]) => y));
        const eq = same.length >= 2;
        out.push({
          price: lvl,
          side,
          strong: eq,
          label: side === "buy" ? (eq ? "Equal highs — stops above" : "Untaken swing high") : eq ? "Equal lows — stops below" : "Untaken swing low",
        });
      });
    };
    group(highs.filter((h) => h > price), "buy");
    group(lows.filter((l) => l < price), "sell");
  }
  const today = bars.length ? istDay(bars[bars.length - 1].time) : null;
  const prev = [...daily].reverse().find((d) => istDay(d.time) !== today);
  if (prev) {
    if (prev.high > price) out.push({ price: prev.high, side: "buy", strong: true, label: "Previous day high — stops above" });
    if (prev.low < price) out.push({ price: prev.low, side: "sell", strong: true, label: "Previous day low — stops below" });
  }
  // nearest three on each side
  const above = out.filter((p) => p.side === "buy").sort((a, b) => a.price - b.price).slice(0, 3);
  const below = out.filter((p) => p.side === "sell").sort((a, b) => b.price - a.price).slice(0, 3);
  return [...above, ...below];
}

/** Today's volume so far against the same time of day on earlier sessions (needs proxy/real volume). */
export function relativeVolume(bars: Candle[]): number | null {
  const ss = splitSessions(bars.filter((c) => c.volume > 0));
  if (ss.length < 2) return null;
  const tod = (t: number) => (t + 19800) % 86400; // seconds since midnight IST
  const today = ss[ss.length - 1];
  if (today.length < 2) return null;
  const upto = tod(today[today.length - 1].time);
  const sum = (xs: Candle[]) => xs.filter((c) => tod(c.time) <= upto).reduce((a, c) => a + c.volume, 0);
  const past = ss.slice(0, -1).map(sum).filter((v) => v > 0);
  if (!past.length) return null;
  const avg = past.reduce((a, b) => a + b, 0) / past.length;
  return avg ? sum(today) / avg : null;
}

const f0 = (x: number | null | undefined) => (x == null ? "—" : Math.round(x).toLocaleString("en-IN"));
const lakh = (x: number) => `${(x / 1e5).toFixed(Math.abs(x) >= 1e6 ? 0 : 1)} L`;

/** Plain-English read of volume, liquidity and the desk's order flow at `price`. */
export function flowRead(args: {
  price: number | null;
  today: VolumeProfile | null;
  composite: VolumeProfile | null;
  pools: Pool[];
  rvol: number | null;
  flow: DeskIndex["flow"] | null;
}): { volume: ReadLine[]; liquidity: ReadLine[]; flow: ReadLine[] } {
  const { price, today, composite, pools, rvol, flow } = args;
  const volume: ReadLine[] = [];
  const liquidity: ReadLine[] = [];
  const of: ReadLine[] = [];
  if (price != null && today) {
    if (price > today.vah) volume.push({ tone: "up", text: `Above today's value area (VAH ${f0(today.vah)}) — buyers accepted higher prices; holding above keeps the auction moving up.` });
    else if (price < today.val) volume.push({ tone: "down", text: `Below today's value area (VAL ${f0(today.val)}) — sellers in control; back inside value would mean the move failed.` });
    else volume.push({ tone: "neutral", text: `Inside today's value area ${f0(today.val)}–${f0(today.vah)} (POC ${f0(today.poc)}) — two-way trade; breaks out of value matter more than moves inside it.` });
  }
  if (price != null && composite?.hvn.length) {
    const tol = composite.step * 1.5;
    const on = composite.hvn.find((h) => Math.abs(h.price - price) <= tol);
    const above = composite.hvn.filter((h) => h.price > price + tol).sort((a, b) => a.price - b.price)[0];
    const below = composite.hvn.filter((h) => h.price < price - tol).sort((a, b) => b.price - a.price)[0];
    const lvnBetween = composite.lvn.find((l) => (!below || l.price > below.price) && (!above || l.price < above.price));
    if (on) volume.push({ tone: "accent", text: `Sitting on a high-volume node (${f0(on.price)}, 5-day profile) — price tends to stall and rotate here; breakouts from inside it need volume.` });
    else if (lvnBetween && above && below)
      volume.push({ tone: "accent", text: `In a thin (low-volume) zone between HVN ${f0(below.price)} and HVN ${f0(above.price)} — moves through here are usually quick; expect price to reach one of them.` });
    else
      volume.push({
        tone: "neutral",
        text: `Nearest high-volume nodes: ${above ? `${f0(above.price)} above` : "none above"}${below ? `, ${f0(below.price)} below` : ""} — likely pause points for any move.`,
      });
  }
  if (rvol != null)
    volume.push(
      rvol >= 1.3
        ? { tone: "up", text: `Volume ${rvol.toFixed(1)}× normal for this time of day — real participation; breaks are more trustworthy.` }
        : rvol <= 0.75
          ? { tone: "down", text: `Volume only ${rvol.toFixed(1)}× normal for this time — thin market; breaks fail more often, insist on the retest.` }
          : { tone: "neutral", text: `Volume ${rvol.toFixed(1)}× normal for this time of day.` },
    );

  const ch: ChainFlow | null = flow?.chain ?? null;
  const above = pools.filter((p) => p.side === "buy");
  const below = pools.filter((p) => p.side === "sell");
  if (above[0]) liquidity.push({ tone: "neutral", text: `Buy-side liquidity: ${above.map((p) => `${f0(p.price)}${p.strong ? "*" : ""}`).join(", ")} — stops of shorts sit above these; a spike through and straight back below is a classic trap.` });
  if (below[0]) liquidity.push({ tone: "neutral", text: `Sell-side liquidity: ${below.map((p) => `${f0(p.price)}${p.strong ? "*" : ""}`).join(", ")} — longs' stops sit below; a flush through and back above is the mirror trap.` });
  if (ch?.call_wall) liquidity.push({ tone: "down", text: `Call wall ${f0(ch.call_wall.strike)} (${lakh(ch.call_wall.oi)} OI${ch.call_wall.chg ? `, ${ch.call_wall.chg > 0 ? "+" : ""}${lakh(ch.call_wall.chg)} today` : ""}) — option writers defend this ceiling.` });
  if (ch?.put_wall) liquidity.push({ tone: "up", text: `Put wall ${f0(ch.put_wall.strike)} (${lakh(ch.put_wall.oi)} OI${ch.put_wall.chg ? `, ${ch.put_wall.chg > 0 ? "+" : ""}${lakh(ch.put_wall.chg)} today` : ""}) — writers defend this floor.` });

  if (flow?.futures) of.push({ tone: toneOf(flow.futures.tone), text: `Futures: ${flow.futures.label} — ${flow.futures.words}` });
  if (flow?.intraday) of.push({ tone: toneOf(flow.intraday.tone), text: `Last ${flow.intraday.window_min} min: ${flow.intraday.label} — ${flow.intraday.words}` });
  if (ch) {
    const w = ch.net_writing;
    of.push({
      tone: w > 0 ? "up" : w < 0 ? "down" : "neutral",
      text: `Option writers near the money: ${w > 0 ? "more puts written than calls (floor building)" : w < 0 ? "more calls written than puts (ceiling building)" : "balanced"}${ch.top_call_writing ? ` · fresh call writing ${f0(ch.top_call_writing.strike)}` : ""}${ch.top_put_writing ? ` · fresh put writing ${f0(ch.top_put_writing.strike)}` : ""}${ch.pcr_near != null ? ` · PCR ${ch.pcr_near}` : ""}.`,
    });
    if (ch.range_low != null && ch.range_high != null)
      of.push({ tone: "neutral", text: `Options price a move to ${f0(ch.range_low)}–${f0(ch.range_high)} by expiry (ATM straddle ${f0(ch.straddle)}) — targets beyond this need a real trend day.` });
  }
  return { volume, liquidity, flow: of };
}

/** Desk tones run −1 (bearish) … +1 (bullish). */
function toneOf(t: number | null | undefined): ReadLine["tone"] {
  return t == null ? "neutral" : t > 0.15 ? "up" : t < -0.15 ? "down" : "neutral";
}

/**
 * What stands between a setup's entry and its first target: high-volume nodes
 * (price stalls there) and the option writers' walls.
 */
export function obstacles(side: "bull" | "bear", entry: number, t1: number, composite: VolumeProfile | null, ch: ChainFlow | null): string[] {
  const lo = Math.min(entry, t1);
  const hi = Math.max(entry, t1);
  const pad = (hi - lo) * 0.1; // a node right at the entry or the target isn't "in the way"
  const inWay = (p: number) => p > lo + pad && p < hi - pad;
  const out: string[] = [];
  composite?.hvn.filter((h) => inWay(h.price)).forEach((h) => out.push(`HVN ${f0(h.price)}`));
  if (side === "bull" && ch?.call_wall && inWay(ch.call_wall.strike)) out.push(`call wall ${f0(ch.call_wall.strike)}`);
  if (side === "bear" && ch?.put_wall && inWay(ch.put_wall.strike)) out.push(`put wall ${f0(ch.put_wall.strike)}`);
  return out;
}
