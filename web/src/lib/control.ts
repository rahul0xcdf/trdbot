import "server-only";
import { randomBytes, timingSafeEqual } from "crypto";
import { readFileSync } from "fs";
import path from "path";

/**
 * Local engine control — the website's server proxies an ALLOWLIST of operations to the supervisor
 * (engine/service/supervisor.py, 127.0.0.1:8765). The browser never sees the control token.
 *
 * Every request must pass, in order:
 *   1 local-only   not on Vercel, and the request Host is localhost / 127.0.0.1
 *   2 same origin  POST Origin header equals the request's own origin
 *   3 CSRF         POST carries x-csrf-token equal to the HttpOnly trdbot_csrf cookie (GET /api/control/csrf)
 *   4 allowlist    the operation is one of OPS, its body validated by the route
 *   5 rate limit   ≤ 1 call per operation per second and ≤ 40 control calls per minute
 */

export const OPS = {
  // GET
  status: { method: "GET", path: "/status" },
  logs: { method: "GET", path: "/logs" },
  jobs: { method: "GET", path: "/jobs" },
  config_get: { method: "GET", path: "/config" },
  export: { method: "GET", path: "/export/paper.csv" },
  // POST
  "engine.start": { method: "POST", path: "/engine/start" },
  "engine.stop": { method: "POST", path: "/engine/stop" },
  "engine.restart": { method: "POST", path: "/engine/restart" },
  pause: { method: "POST", path: "/pause" },
  resume: { method: "POST", path: "/resume" },
  publish: { method: "POST", path: "/publish" },
  reload: { method: "POST", path: "/reload" },
  "telegram.test": { method: "POST", path: "/telegram/test" },
  analyse: { method: "POST", path: "/analyse" },
  report: { method: "POST", path: "/report" },
  config: { method: "POST", path: "/config" },
  strategies: { method: "POST", path: "/strategies" },
  "provider.health": { method: "POST", path: "/provider/health" },
  backtest: { method: "POST", path: "/backtest" },
} as const;
export type Op = keyof typeof OPS;

function rootEnvToken(): string | null {
  try {
    const txt = readFileSync(path.join(process.cwd(), "..", ".env"), "utf8");
    const m = txt.match(/^\s*ENGINE_CONTROL_TOKEN\s*=\s*"?([^"\n]+)"?\s*$/m);
    return m ? m[1].trim() : null;
  } catch {
    return null;
  }
}

export function controlToken(): string | null {
  return process.env.ENGINE_CONTROL_TOKEN?.trim() || rootEnvToken();
}

export function controlUrl(): string {
  return process.env.ENGINE_CONTROL_URL || "http://127.0.0.1:8765";
}

export function localOnly(req: Request): string | null {
  if (process.env.VERCEL) return "engine control is only available on the local website (it cannot reach your laptop)";
  if (process.env.TRDBOT_LOCAL_CONTROL === "0") return "local control disabled (TRDBOT_LOCAL_CONTROL=0)";
  const host = (req.headers.get("host") || "").split(":")[0];
  if (!["localhost", "127.0.0.1", "[::1]"].includes(host)) return "engine control is served on localhost only";
  if (!controlToken()) return "ENGINE_CONTROL_TOKEN not found (run `./trdbot up` once to create it)";
  return null;
}

export function sameOrigin(req: Request): boolean {
  const origin = req.headers.get("origin");
  const host = req.headers.get("host");
  if (!origin || !host) return false;
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}

export const CSRF_COOKIE = "trdbot_csrf";

export function newCsrf(): string {
  return randomBytes(24).toString("hex");
}

export function csrfOk(req: Request): boolean {
  const header = req.headers.get("x-csrf-token") || "";
  const cookie = (req.headers.get("cookie") || "").split(/;\s*/).find((c) => c.startsWith(`${CSRF_COOKIE}=`))?.slice(CSRF_COOKIE.length + 1) || "";
  if (!header || header.length !== cookie.length) return false;
  return timingSafeEqual(Buffer.from(header), Buffer.from(cookie));
}

const g = globalThis as unknown as { __ctlRate?: { last: Map<string, number>; window: number[] } };

export function rateOk(op: string): boolean {
  const r = (g.__ctlRate ??= { last: new Map(), window: [] });
  const now = Date.now();
  r.window = r.window.filter((t) => now - t < 60_000);
  if (r.window.length >= 40) return false;
  if (now - (r.last.get(op) ?? 0) < 1000) return false;
  r.last.set(op, now);
  r.window.push(now);
  return true;
}

export async function callSupervisor(op: Op, body?: unknown, query = ""): Promise<Response> {
  const spec = OPS[op];
  const token = controlToken() as string;
  try {
    const r = await fetch(`${controlUrl()}${spec.path}${query}`, {
      method: spec.method,
      headers: { "X-Engine-Token": token, "Content-Type": "application/json" },
      body: spec.method === "POST" ? JSON.stringify(body ?? {}) : undefined,
      cache: "no-store",
      signal: AbortSignal.timeout(op === "report" || op === "analyse" ? 130_000 : op === "provider.health" ? 90_000 : 30_000),
    });
    const ct = r.headers.get("content-type") || "application/json";
    return new Response(await r.text(), { status: r.status, headers: { "Content-Type": ct, "Cache-Control": "no-store" } });
  } catch (e) {
    return Response.json(
      { error: "supervisor not reachable — start it with `./trdbot up`", detail: (e as Error).message, supervisor: "down" },
      { status: 503 },
    );
  }
}
