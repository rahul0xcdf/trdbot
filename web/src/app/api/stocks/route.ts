import { getStore } from "@/lib/store";

export const dynamic = "force-dynamic";

/** GET /api/stocks — the latest stock options radar (modules/stocks.py). */
export async function GET() {
  try {
    const stocks = await (await getStore()).getStocks();
    return Response.json({ stocks }, { headers: { "Cache-Control": "no-store" } });
  } catch (e) {
    return Response.json({ stocks: null, error: (e as Error).message });
  }
}
