import { z } from "zod";
import { callSupervisor, CSRF_COOKIE, csrfOk, localOnly, newCsrf, OPS, rateOk, sameOrigin, type Op } from "@/lib/control";

export const dynamic = "force-dynamic";
export const maxDuration = 150;

/**
 * /api/control/<op> — local-only proxy to the engine supervisor (see lib/control.ts for the checks).
 *   GET  /api/control/csrf            issue the CSRF token (cookie + body)
 *   GET  /api/control/status|logs|jobs|export
 *   POST /api/control/<action>        allowlisted actions with validated bodies
 */
const BODIES: Partial<Record<Op, z.ZodTypeAny>> = {
  report: z.object({ kind: z.enum(["premarket", "opening", "midday", "eod", "weekly", "monthly"]) }),
  config: z.object({
    key: z.string().regex(/^[a-z_]+(\.[a-z0-9_]+){1,3}$/),
    value: z.union([z.number(), z.boolean(), z.string().max(40), z.array(z.string().max(40)).max(30)]),
  }),
  strategies: z.object({ id: z.string().regex(/^[A-Z_]{3,40}$/), enabled: z.boolean() }),
  backtest: z.object({ instruments: z.array(z.enum(["NIFTY", "SENSEX"])).max(2) }),
};

export async function GET(req: Request, ctx: { params: Promise<{ op: string }> }) {
  const { op } = await ctx.params;
  const deny = localOnly(req);
  if (deny) return Response.json({ error: deny, local: false }, { status: 403 });
  if (op === "csrf") {
    const tok = newCsrf();
    return Response.json(
      { csrf: tok },
      { headers: { "Set-Cookie": `${CSRF_COOKIE}=${tok}; Path=/api/control; HttpOnly; SameSite=Strict`, "Cache-Control": "no-store" } },
    );
  }
  if (!(op in OPS) || OPS[op as Op].method !== "GET") return Response.json({ error: "unknown operation" }, { status: 404 });
  const n = new URL(req.url).searchParams.get("n");
  const query = op === "logs" && n && /^\d{1,4}$/.test(n) ? `?n=${n}` : "";
  return callSupervisor(op as Op, undefined, query);
}

export async function POST(req: Request, ctx: { params: Promise<{ op: string }> }) {
  const { op } = await ctx.params;
  const deny = localOnly(req);
  if (deny) return Response.json({ error: deny }, { status: 403 });
  if (!sameOrigin(req)) return Response.json({ error: "cross-origin request refused" }, { status: 403 });
  if (!csrfOk(req)) return Response.json({ error: "missing or invalid CSRF token — reload the page" }, { status: 403 });
  if (!(op in OPS) || OPS[op as Op].method !== "POST") return Response.json({ error: "unknown operation" }, { status: 404 });
  if (!rateOk(op)) return Response.json({ error: "too many requests — wait a moment" }, { status: 429 });
  let body: unknown = {};
  const schema = BODIES[op as Op];
  if (schema) {
    let raw: unknown;
    try {
      raw = await req.json();
    } catch {
      return Response.json({ error: "body must be JSON" }, { status: 400 });
    }
    const p = schema.safeParse(raw);
    if (!p.success) return Response.json({ error: "invalid body", issues: p.error.issues.slice(0, 3) }, { status: 400 });
    body = p.data;
  }
  return callSupervisor(op as Op, body);
}
