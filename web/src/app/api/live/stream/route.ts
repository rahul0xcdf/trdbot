export const dynamic = "force-dynamic";
export const runtime = "nodejs";

/**
 * GET /api/live/stream — every live tick as Server-Sent Events, relayed from the engine running on this
 * laptop (control API /ticks, 127.0.0.1 only). On the hosted site there is no local engine: it answers 503
 * at once and the browser falls back to polling /api/live.
 */
export async function GET(req: Request) {
  if (process.env.VERCEL) return new Response("no local engine on the hosted site", { status: 503 });
  const port = process.env.ENGINE_INTERNAL_PORT || String(Number(process.env.ENGINE_CONTROL_PORT || 8765) + 1);
  const url = process.env.ENGINE_TICKS_URL || `http://127.0.0.1:${port}/ticks`;
  try {
    const r = await fetch(url, { signal: req.signal, cache: "no-store" });
    if (!r.ok || !r.body) return new Response("engine stream unavailable", { status: 503 });
    return new Response(r.body, {
      headers: { "Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-store, no-transform", Connection: "keep-alive", "X-Accel-Buffering": "no" },
    });
  } catch {
    return new Response("engine not running", { status: 503 });
  }
}
