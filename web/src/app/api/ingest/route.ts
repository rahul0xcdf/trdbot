import { revalidatePath } from "next/cache";
import { getStore, isDemo } from "@/lib/store";
import { DeskIn, EngineHeartbeatIn, EngineIn, EngineLabIn, LabIn, MetricsIn, SnapshotIn, StocksIn, toMetricRows, toSnapshot, tokenOk } from "@/lib/ingest";
import type { DeskPayload, LabReport } from "@/lib/desk-types";
import type { StockRadar } from "@/lib/stock-types";

export const dynamic = "force-dynamic";

/**
 * POST /api/ingest — called by the Python engine (modules/publish.py).
 * Auth: Authorization: Bearer <INGEST_TOKEN>.
 * Body: a snapshot payload, {kind: "metrics", rows: [...]} from tools/backfill_web.py,
 * {kind: "desk", ...} from live.py (live desk + paper trades), or {kind: "stocks", ...}
 * from modules/stocks.py (the Stocks page).
 */
export async function POST(req: Request) {
  if (!tokenOk(req.headers.get("authorization"), process.env.INGEST_TOKEN)) {
    return Response.json({ error: "unauthorized" }, { status: 401 });
  }
  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return Response.json({ error: "invalid JSON" }, { status: 400 });
  }
  const store = await getStore();
  const kind = (body as { kind?: string })?.kind;

  // Local engine (engine/service/publisher.py): heartbeat, full state, lab reports.
  if (kind === "engine_heartbeat" || kind === "engine" || kind === "engine_lab") {
    const schema = kind === "engine" ? EngineIn : kind === "engine_lab" ? EngineLabIn : EngineHeartbeatIn;
    const r = schema.safeParse(body);
    if (!r.success) return Response.json({ error: `invalid ${kind}`, issues: r.error.issues.slice(0, 5) }, { status: 422 });
    await store.putDoc(kind, r.data.generated_at, r.data);
    return Response.json({ ok: true, id: `${kind}:${r.data.generated_at}`, storage: store.kind });
  }

  if (kind === "desk") {
    const d = DeskIn.safeParse(body);
    if (!d.success) return Response.json({ error: "invalid desk payload", issues: d.error.issues.slice(0, 5) }, { status: 422 });
    await store.putDesk(d.data as unknown as DeskPayload);
    return Response.json({ ok: true, id: `desk:${d.data.generated_at}`, storage: store.kind });
  }

  if ((body as { kind?: string })?.kind === "lab") {
    const l = LabIn.safeParse(body);
    if (!l.success) return Response.json({ error: "invalid lab report", issues: l.error.issues.slice(0, 5) }, { status: 422 });
    await store.putLab(l.data as unknown as LabReport);
    return Response.json({ ok: true, id: `lab:${l.data.generated_at}`, storage: store.kind });
  }

  if ((body as { kind?: string })?.kind === "stocks") {
    const s = StocksIn.safeParse(body);
    if (!s.success) return Response.json({ error: "invalid stock radar", issues: s.error.issues.slice(0, 5) }, { status: 422 });
    await store.putStocks(s.data as unknown as StockRadar);
    return Response.json({ ok: true, id: `stocks:${s.data.generated_at}`, storage: store.kind });
  }

  if ((body as { kind?: string })?.kind === "metrics") {
    const m = MetricsIn.safeParse(body);
    if (!m.success) return Response.json({ error: "invalid metrics", issues: m.error.issues.slice(0, 5) }, { status: 422 });
    const n = await store.putMetrics(toMetricRows(m.data));
    return Response.json({ ok: true, id: `metrics:${n}`, rows: n });
  }

  const p = SnapshotIn.safeParse(body);
  if (!p.success) return Response.json({ error: "invalid snapshot", issues: p.error.issues.slice(0, 5) }, { status: 422 });
  const snap = toSnapshot(p.data);
  if (isDemo()) snap.demo = true;
  await store.putSnapshot(snap);
  revalidatePath("/", "layout");
  return Response.json({ ok: true, id: snap.id, storage: store.kind });
}
