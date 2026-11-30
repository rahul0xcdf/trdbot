import { getStore } from "@/lib/store";

export const dynamic = "force-dynamic";

/** GET /api/lab — the latest strategy-lab report (tools/strategy_lab.py). */
export async function GET() {
  try {
    const lab = await (await getStore()).getLab();
    return Response.json({ lab }, { headers: { "Cache-Control": "no-store" } });
  } catch (e) {
    return Response.json({ lab: null, error: (e as Error).message });
  }
}
