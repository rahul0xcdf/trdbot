import { getStore } from "@/lib/store";
import { liveness, type EngineHeartbeat } from "@/lib/engine-types";

export const dynamic = "force-dynamic";

/**
 * GET /api/engine[?instrument=NIFTY&candles=0] — the engine's latest full state
 * (structure, zones, decisions, paper book) plus its liveness. `candles=0`
 * drops the candle arrays for light clients.
 */
export async function GET(req: Request) {
  const q = new URL(req.url).searchParams;
  const store = await getStore();
  const [doc, hb] = await Promise.all([
    store.getDoc<Record<string, unknown> & { generated_at: string; instruments?: Record<string, Record<string, unknown>> }>("engine"),
    store.getDoc<EngineHeartbeat>("engine_heartbeat"),
  ]);
  const status = liveness(hb?.payload ?? null, hb?.received_at ?? null, Date.now(), doc?.payload?.generated_at ?? null);
  if (!doc) return Response.json({ status, state: null }, { headers: { "Cache-Control": "no-store" } });
  const state = { ...doc.payload, received_at: doc.received_at };
  const only = q.get("instrument")?.toUpperCase();
  if (state.instruments) {
    const out: Record<string, Record<string, unknown>> = {};
    for (const [k, v] of Object.entries(state.instruments)) {
      if (only && k !== only) continue;
      out[k] = q.get("candles") === "0" ? { ...v, candles: undefined } : v;
    }
    state.instruments = out;
  }
  return Response.json({ status, state }, { headers: { "Cache-Control": "no-store" } });
}
