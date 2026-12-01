import { z } from "zod";
import { tokenOk } from "@/lib/ingest";
import { getStore } from "@/lib/store";

export const dynamic = "force-dynamic";

const StrategyId = z.string().regex(/^[a-z0-9_]{1,40}$/);

const SettingsIn = z.object({
  capital: z.number().min(1000).max(1e8),
  risk_per_trade_pct: z.number().min(0.25).max(25),
  daily_loss_limit_pct: z.number().min(0.5).max(50),
  max_trades_per_day: z.number().int().min(1).max(5),
  max_capital_per_trade_pct: z.number().min(10).max(100),
  instruments: z.array(z.enum(["NIFTY", "BANKNIFTY"])).min(1),
  min_rr: z.number().min(1).max(4),
  lot_NIFTY: z.number().int().min(1).max(1000),
  lot_BANKNIFTY: z.number().int().min(1).max(1000),
  vix_max: z.number().min(10).max(80),
  start_date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/).nullable(),
  // Strategy toggles: ids are checked again by the desk (modules/paper.settings_from).
  strategies: z.array(StrategyId).max(40).nullable(),
  /** the strategies the Settings page listed when saved — ones added to the code later still run */
  strategies_known: z.array(StrategyId).max(40).nullable(),
  primary_strategy: StrategyId,
}).partial();

/** GET /api/paper/settings — the saved paper-trading settings (public read). */
export async function GET() {
  try {
    const s = await (await getStore()).getSettings();
    return Response.json({ settings: s?.settings ?? null, updated_at: s?.updated_at ?? null, protected: passcodeSet() });
  } catch (e) {
    return Response.json({ settings: null, error: (e as Error).message, protected: passcodeSet() });
  }
}

function passcodeSet() {
  return !!(process.env.SETTINGS_PASSCODE || process.env.INGEST_TOKEN);
}

/**
 * PUT /api/paper/settings — save settings. The site has no login, so a write
 * needs the passcode: SETTINGS_PASSCODE (or, if unset, INGEST_TOKEN), sent
 * as "Authorization: Bearer <passcode>". Without either set (local dev
 * only), writes are open.
 */
export async function PUT(req: Request) {
  const code = process.env.SETTINGS_PASSCODE || process.env.INGEST_TOKEN;
  if (code && !tokenOk(req.headers.get("authorization"), code)) {
    return Response.json({ error: "wrong passcode" }, { status: 401 });
  }
  if (!code && process.env.VERCEL) {
    return Response.json({ error: "Set SETTINGS_PASSCODE in Vercel before saving settings." }, { status: 403 });
  }
  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return Response.json({ error: "invalid JSON" }, { status: 400 });
  }
  const p = SettingsIn.safeParse(body);
  if (!p.success) return Response.json({ error: "invalid settings", issues: p.error.issues.slice(0, 5) }, { status: 422 });
  const store = await getStore();
  await store.putSettings(p.data);
  return Response.json({ ok: true, settings: p.data });
}
