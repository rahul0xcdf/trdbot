import { getStore } from "@/lib/store";

export const dynamic = "force-dynamic";

/**
 * GET /api/paper/book — what live.py needs to resume: today's desk state and
 * every stored trade. Read-only; nothing here is secret.
 */
export async function GET() {
  try {
    const store = await getStore();
    const [desk, trades] = await Promise.all([store.getDesk(), store.listTrades(2000)]);
    const state = desk?.paper ? { ...desk.paper, updated_at: desk.generated_at } : null;
    return Response.json({ state, trades }, { headers: { "Cache-Control": "no-store" } });
  } catch (e) {
    return Response.json({ state: null, trades: [], error: (e as Error).message }, { status: 500 });
  }
}
