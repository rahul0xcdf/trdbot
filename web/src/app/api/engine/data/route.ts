import { z } from "zod";
import { engineDb, INSTRUMENTS } from "@/lib/engine-db";

export const dynamic = "force-dynamic";

/**
 * GET /api/engine/data?view=… — read-only views over the engine's Neon tables (engine-db.ts).
 * Every parameter is validated; unknown views are rejected. No view computes anything new.
 */
const Q = z.object({
  view: z.enum(["signals", "zones", "options", "paper", "reports", "news", "notifications", "events", "strategies",
    "candles", "regimes", "futures", "config", "risk"]),
  instrument: z.enum(INSTRUMENTS).optional(),
  tf: z.enum(["1m", "5m", "15m", "30m", "1h", "4h", "1d"]).optional(),
  kind: z.enum(["premarket", "opening", "midday", "eod", "weekly", "monthly", "manual"]).optional(),
  limit: z.coerce.number().int().min(1).max(2000).optional(),
});

export async function GET(req: Request) {
  const p = Q.safeParse(Object.fromEntries(new URL(req.url).searchParams));
  if (!p.success) return Response.json({ error: "bad query", issues: p.error.issues.slice(0, 3) }, { status: 400 });
  const { view, instrument, tf, kind, limit } = p.data;
  const inst = instrument ?? "NIFTY";
  try {
    let body: unknown;
    switch (view) {
      case "signals":
        body = await engineDb.signals(instrument ?? null, limit ?? 200);
        break;
      case "zones":
        body = await engineDb.zones(inst, limit ?? 200);
        break;
      case "options": {
        const [m, d] = await Promise.all([engineDb.optionMetrics(inst, limit ?? 400), engineDb.ivDaily(inst)]);
        body = { metrics: m, daily: d };
        break;
      }
      case "paper": {
        const [pos, ex, day, fwd] = await Promise.all([
          engineDb.positions(limit ?? 300),
          engineDb.executions(400),
          engineDb.dayState(),
          engineDb.forward(500),
        ]);
        body = { positions: pos, executions: ex, days: day, forward: fwd };
        break;
      }
      case "reports":
        body = await engineDb.reports(kind ?? null, limit ?? 40);
        break;
      case "news": {
        const [n, e] = await Promise.all([engineDb.news(limit ?? 80), engineDb.econ()]);
        body = { news: n, events: e };
        break;
      }
      case "notifications":
        body = await engineDb.notifications(limit ?? 100);
        break;
      case "events":
        body = await engineDb.events(limit ?? 200);
        break;
      case "strategies": {
        const [perf, runs] = await Promise.all([engineDb.strategyPerf(), engineDb.backtests()]);
        body = { performance: perf, runs };
        break;
      }
      case "candles":
        body = await engineDb.candles(inst, tf ?? "5m", limit ?? 400);
        break;
      case "regimes":
        body = await engineDb.regimes(inst, limit ?? 100);
        break;
      case "futures":
        body = await engineDb.futures(inst, limit ?? 400);
        break;
      case "config":
        body = await engineDb.config();
        break;
      case "risk":
        body = await engineDb.riskEvents(limit ?? 100);
        break;
    }
    return Response.json(body, { headers: { "Cache-Control": "no-store" } });
  } catch (e) {
    return Response.json({ error: (e as Error).message }, { status: 500 });
  }
}
