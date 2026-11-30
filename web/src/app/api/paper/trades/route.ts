import { getStore } from "@/lib/store";

export const dynamic = "force-dynamic";

/** GET /api/paper/trades?limit= — every paper trade (newest first). */
export async function GET(req: Request) {
  const limit = Math.min(Math.max(Number(new URL(req.url).searchParams.get("limit") ?? 500) || 500, 1), 2000);
  try {
    const trades = await (await getStore()).listTrades(limit);
    return Response.json({ trades }, { headers: { "Cache-Control": "no-store" } });
  } catch (e) {
    return Response.json({ trades: [], error: (e as Error).message });
  }
}
