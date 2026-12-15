import { engineDb } from "@/lib/engine-db";

export const dynamic = "force-dynamic";

/**
 * GET /api/live — the latest live tick of each index as the engine last stored it (ops.service_state,
 * refreshed every second while the market is open). The hosted site polls this; the local site streams
 * every tick from /api/live/stream instead.
 */
export async function GET() {
  try {
    const r = await engineDb.liveTicks();
    const row = r.rows[0];
    return Response.json(
      { available: r.available, note: r.note, at: row?.value?.at ?? null, ticks: row?.value?.ticks ?? {}, updated_at: row?.updated_at ?? null },
      { headers: { "Cache-Control": "no-store" } },
    );
  } catch (e) {
    return Response.json({ available: false, note: (e as Error).message, ticks: {} }, { status: 200, headers: { "Cache-Control": "no-store" } });
  }
}
