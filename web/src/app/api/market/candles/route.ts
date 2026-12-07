import { isYahooSymbolSafe, resolveInstrument } from "@/lib/instruments";
import { getCandles } from "@/lib/market";

export const dynamic = "force-dynamic";

/** The simple chart's range buttons → [Yahoo range, interval]. */
const TF: Record<string, [string, string]> = {
  "1D": ["1d", "5m"],
  "5D": ["5d", "15m"],
  "1M": ["1mo", "1h"],
  "6M": ["6mo", "1d"],
  "1Y": ["1y", "1d"],
};

/**
 * The live (GoCharting) chart's resolutions → [full-history range, live-update range, Yahoo interval].
 * Ranges are the most Yahoo serves for each interval (and the api/yf.py bridge allows).
 */
const RES: Record<string, [string, string, string]> = {
  "1m": ["5d", "1d", "1m"],
  "5m": ["60d", "1d", "5m"],
  "15m": ["60d", "1d", "15m"],
  "30m": ["60d", "1d", "30m"],
  "1h": ["1y", "5d", "1h"],
  "1D": ["5y", "5d", "1d"],
  "1W": ["5y", "1mo", "1wk"],
};

/**
 * GET /api/market/candles?key=NIFTY&tf=1D            (simple chart)
 * GET /api/market/candles?key=NIFTY&res=5m[&live=1]  (live chart: full history, or just the latest bars)
 * Raw OHLCV from Yahoo Finance.
 */
export async function GET(req: Request) {
  const q = new URL(req.url).searchParams;
  const inst = resolveInstrument(q.get("key") ?? "NIFTY");
  if (!isYahooSymbolSafe(inst.yahoo)) return Response.json({ error: "bad symbol" }, { status: 400 });
  const res = q.get("res");
  if (res) {
    const r = RES[res];
    if (!r) return Response.json({ error: "bad resolution" }, { status: 400 });
    return Response.json(await getCandles(inst, q.get("live") === "1" ? r[1] : r[0], r[2]));
  }
  const [range, interval] = TF[q.get("tf") ?? "1D"] ?? TF["1D"];
  return Response.json(await getCandles(inst, range, interval));
}
