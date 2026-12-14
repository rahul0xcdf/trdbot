import { getStore } from "@/lib/store";
import { liveness, type EngineHeartbeat } from "@/lib/engine-types";

export const dynamic = "force-dynamic";

/**
 * GET /api/engine/status — is the local engine alive, and what is it doing?
 * Liveness comes only from the age of the engine's last heartbeat
 * (lib/engine-types.liveness), never from this site's own refresh.
 */
export async function GET() {
  const store = await getStore();
  const [hb, st] = await Promise.all([store.getDoc<EngineHeartbeat>("engine_heartbeat"), store.getDoc<{ generated_at: string }>("engine")]);
  const s = liveness(hb?.payload ?? null, hb?.received_at ?? null, Date.now(), st?.payload?.generated_at ?? null);
  return Response.json(s, { headers: { "Cache-Control": "no-store" } });
}
