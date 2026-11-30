import { getStore } from "@/lib/store";

export const dynamic = "force-dynamic";

/** GET /api/desk?v=<generated_at> — the latest live-desk payload ({unchanged:true} if v is current). */
export async function GET(req: Request) {
  const v = new URL(req.url).searchParams.get("v");
  try {
    const desk = await (await getStore()).getDesk();
    if (!desk) return Response.json({ desk: null, server_time: new Date().toISOString() });
    if (v && v === desk.generated_at) return Response.json({ unchanged: true, server_time: new Date().toISOString() });
    return Response.json({ desk, server_time: new Date().toISOString() }, { headers: { "Cache-Control": "no-store" } });
  } catch (e) {
    return Response.json({ desk: null, error: (e as Error).message, server_time: new Date().toISOString() }, { status: 200 });
  }
}
