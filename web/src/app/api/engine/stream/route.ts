import { getStore } from "@/lib/store";
import { liveness, type EngineHeartbeat } from "@/lib/engine-types";

export const dynamic = "force-dynamic";
export const maxDuration = 60;

/**
 * GET /api/engine/stream — Server-Sent Events with the engine status.
 * Sends a "status" event whenever the heartbeat or the full state changes
 * (checked every 3 s) and a comment ping every 15 s. The connection closes
 * after ~55 s (serverless limit); EventSource reconnects on its own.
 */
export async function GET(req: Request) {
  const enc = new TextEncoder();
  const store = await getStore();
  let closed = false;
  req.signal.addEventListener("abort", () => (closed = true));
  const stream = new ReadableStream({
    async start(controller) {
      const t0 = Date.now();
      let last = "";
      let lastPing = Date.now();
      controller.enqueue(enc.encode("retry: 3000\n\n"));
      while (!closed && Date.now() - t0 < 55_000) {
        try {
          const [hb, st] = await Promise.all([store.getDoc<EngineHeartbeat>("engine_heartbeat"), store.getDoc<{ generated_at: string }>("engine")]);
          const s = liveness(hb?.payload ?? null, hb?.received_at ?? null, Date.now(), st?.payload?.generated_at ?? null);
          const key = `${hb?.payload?.generated_at}|${st?.payload?.generated_at}|${s.status}`;
          if (key !== last) {
            last = key;
            controller.enqueue(enc.encode(`event: status\ndata: ${JSON.stringify(s)}\n\n`));
          } else if (Date.now() - lastPing > 15_000) {
            lastPing = Date.now();
            controller.enqueue(enc.encode(`: ping\n\n`));
          }
        } catch (e) {
          controller.enqueue(enc.encode(`event: error\ndata: ${JSON.stringify({ error: (e as Error).message })}\n\n`));
        }
        await new Promise((r) => setTimeout(r, 3000));
      }
      controller.close();
    },
  });
  return new Response(stream, {
    headers: { "Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-store, no-transform", Connection: "keep-alive" },
  });
}
