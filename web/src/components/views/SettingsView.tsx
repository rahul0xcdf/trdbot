"use client";
import { useEffect, useState } from "react";
import { useDesk, usePaperSettings } from "@/lib/client";
import type { PaperDesk, PaperSettings } from "@/lib/desk-types";
import { isoDateIST, num } from "@/lib/format";
import { Chip, Explain, PageHeader, Panel, PanelHead, clsx } from "../ui";

const DEFAULTS: PaperSettings = {
  capital: 20000,
  risk_per_trade_pct: 5,
  daily_loss_limit_pct: 10,
  max_trades_per_day: 2,
  max_capital_per_trade_pct: 80,
  instruments: ["NIFTY", "BANKNIFTY"],
  min_rr: 1.5,
  lot_NIFTY: 65,
  lot_BANKNIFTY: 30,
  entry_start: "09:30",
  entry_end: "14:30",
  square_off: "15:15",
  vix_max: 24,
  start_date: null,
  strategies: null,
  primary_strategy: "trend_pullback",
};

const KEY = "mt-settings-passcode";
const store = {
  get: () => {
    try {
      return localStorage.getItem(KEY) ?? "";
    } catch {
      return "";
    }
  },
  set: (v: string) => {
    try {
      localStorage.setItem(KEY, v);
    } catch {
      /* private mode */
    }
  },
};

export function SettingsView() {
  const { data, reload } = usePaperSettings();
  const { desk } = useDesk();
  const catalog = (desk?.paper as PaperDesk | undefined)?.catalog ?? [];
  const [f, setF] = useState<PaperSettings>(DEFAULTS);
  const [code, setCode] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => setCode(store.get()), []);
  useEffect(() => {
    const saved = data?.settings ?? (desk?.paper as PaperDesk | undefined)?.settings;
    if (saved) setF((x) => ({ ...x, ...saved }));
  }, [data?.settings, desk?.paper]);
  const set = <K extends keyof PaperSettings>(k: K, v: PaperSettings[K]) => setF((x) => ({ ...x, [k]: v }));
  const allIds = catalog.map((c) => c.id);
  // Same rule as the desk (paper.settings_from): a strategy the saved list never knew about is on.
  const known = f.strategies_known ?? null;
  const enabled = f.strategies ? allIds.filter((id) => f.strategies!.includes(id) || (known ? !known.includes(id) : false)) : allIds;
  const toggle = (id: string, on: boolean) => {
    if (on && (id === f.primary_strategy || enabled.length <= 1)) return; // keep the primary and at least one on
    set("strategies", on ? enabled.filter((x) => x !== id) : [...enabled, id]);
  };

  async function save(extra?: Partial<PaperSettings>) {
    setBusy(true);
    setMsg(null);
    const body = { ...f, ...extra };
    const send = {
      capital: Number(body.capital),
      risk_per_trade_pct: Number(body.risk_per_trade_pct),
      daily_loss_limit_pct: Number(body.daily_loss_limit_pct),
      max_trades_per_day: Number(body.max_trades_per_day),
      max_capital_per_trade_pct: Number(body.max_capital_per_trade_pct),
      instruments: body.instruments,
      min_rr: Number(body.min_rr),
      lot_NIFTY: Number(body.lot_NIFTY),
      lot_BANKNIFTY: Number(body.lot_BANKNIFTY),
      vix_max: Number(body.vix_max),
      start_date: body.start_date || null,
      strategies: body.strategies,
      strategies_known: allIds.length ? allIds : (body.strategies_known ?? null),
      primary_strategy: body.primary_strategy,
    };
    try {
      const r = await fetch("/api/paper/settings", {
        method: "PUT",
        headers: { "content-type": "application/json", authorization: `Bearer ${code}` },
        body: JSON.stringify(send),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error ?? `HTTP ${r.status}`);
      store.set(code);
      if (extra) setF((x) => ({ ...x, ...extra }));
      setMsg({ ok: true, text: "Saved. The desk picks these up when it next starts (≈8:45 AM, or the 12:30 handover)." });
      reload();
    } catch (e) {
      setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  const riskRs = (f.capital * f.risk_per_trade_pct) / 100;
  const dayRs = (f.capital * f.daily_loss_limit_pct) / 100;
  return (
    <>
      <PageHeader kicker="Settings" title="Paper trading account">
        Your play-money capital and the risk rules every strategy follows. Nothing here touches a real broker account.
      </PageHeader>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)] lg:gap-5">
        <div className="flex flex-col gap-4 lg:gap-5">
          <Panel>
            <PanelHead title="Money" />
            <div className="grid gap-4 px-4 pb-5 sm:grid-cols-2 sm:px-5">
              <Field label="Starting capital (₹)" hint="Each strategy gets its own account of this size.">
                <input type="number" min={1000} step={1000} value={f.capital} onChange={(e) => set("capital", Number(e.target.value))} className={input} />
              </Field>
              <Field
                label="Risk per trade target (%)"
                hint={`= ₹${num(riskRs, 0)}. If even 1 lot risks more, 1 lot is still taken on the cheapest-risk strike, as long as it stays inside the daily loss limit (₹${num(dayRs, 0)}). Set both equal to never go over.`}
              >
                <input type="number" min={0.25} max={25} step={0.25} value={f.risk_per_trade_pct} onChange={(e) => set("risk_per_trade_pct", Number(e.target.value))} className={input} />
              </Field>
              <Field label="Daily loss limit (%)" hint={`= ₹${num(dayRs, 0)} — stop for the day once lost.`}>
                <input type="number" min={0.5} max={50} step={0.5} value={f.daily_loss_limit_pct} onChange={(e) => set("daily_loss_limit_pct", Number(e.target.value))} className={input} />
              </Field>
              <Field label="Max trades per day" hint="Per strategy. Fewer, better trades lose less.">
                <input type="number" min={1} max={5} value={f.max_trades_per_day} onChange={(e) => set("max_trades_per_day", Number(e.target.value))} className={input} />
              </Field>
              <Field label="Max capital in one trade (%)" hint="Cap on the premium paid for one lot.">
                <input type="number" min={10} max={100} step={5} value={f.max_capital_per_trade_pct} onChange={(e) => set("max_capital_per_trade_pct", Number(e.target.value))} className={input} />
              </Field>
              <Field label="Skip new trades when India VIX ≥" hint="Premiums get too expensive.">
                <input type="number" min={10} max={80} value={f.vix_max} onChange={(e) => set("vix_max", Number(e.target.value))} className={input} />
              </Field>
            </div>
          </Panel>
          <Panel>
            <PanelHead title="Strategies" sub="Which ones trade, and which one sends you Telegram alerts" />
            <div className="divide-y divide-line border-t border-line">
              {catalog.map((c) => {
                const on = enabled.includes(c.id);
                return (
                  <label key={c.id} className="flex cursor-pointer items-start gap-3 px-4 py-3 sm:px-5">
                    <input
                      type="checkbox"
                      checked={on}
                      disabled={on && f.primary_strategy === c.id}
                      title={on && f.primary_strategy === c.id ? "The primary strategy always runs — make another one primary first" : undefined}
                      onChange={() => toggle(c.id, on)}
                      className="mt-1 accent-[var(--color-accent)]"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-medium">{c.name}</span>
                        {f.primary_strategy === c.id ? <Chip tone="accent">primary</Chip> : null}
                      </div>
                      <div className="text-2xs text-dim">{c.summary}</div>
                    </div>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.preventDefault();
                        set("primary_strategy", c.id);
                        if (!on) set("strategies", [...enabled, c.id]); // a primary must run
                      }}
                      className={clsx("press shrink-0 rounded-full border px-2 py-0.5 text-2xs", f.primary_strategy === c.id ? "border-accent-line text-accent" : "border-line text-dim")}
                    >
                      {f.primary_strategy === c.id ? "alerts on" : "make primary"}
                    </button>
                  </label>
                );
              })}
              {!catalog.length ? <p className="px-4 py-3 text-xs text-dim sm:px-5">The strategy list appears once the live desk has published.</p> : null}
            </div>
          </Panel>
        </div>
        <div className="flex flex-col gap-4 lg:gap-5">
          <Panel>
            <PanelHead title="Markets & lots" />
            <div className="grid gap-4 px-4 pb-5 sm:grid-cols-2 sm:px-5">
              {(["NIFTY", "BANKNIFTY"] as const).map((k) => (
                <label key={k} className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={f.instruments.includes(k)}
                    onChange={() => set("instruments", f.instruments.includes(k) ? f.instruments.filter((x) => x !== k) : [...f.instruments, k])}
                    className="accent-[var(--color-accent)]"
                  />
                  Trade {k === "NIFTY" ? "NIFTY 50" : "BANK NIFTY"}
                </label>
              ))}
              <Field label="NIFTY lot size" hint="NSE: 65 since 30 Dec 2025">
                <input type="number" min={1} value={f.lot_NIFTY} onChange={(e) => set("lot_NIFTY", Number(e.target.value))} className={input} />
              </Field>
              <Field label="BANK NIFTY lot size" hint="NSE: 30 since 30 Dec 2025">
                <input type="number" min={1} value={f.lot_BANKNIFTY} onChange={(e) => set("lot_BANKNIFTY", Number(e.target.value))} className={input} />
              </Field>
              <Field label="Minimum reward : risk (desk strategy)" hint="Its target must be at least this many R away.">
                <input type="number" min={1} max={4} step={0.25} value={f.min_rr} onChange={(e) => set("min_rr", Number(e.target.value))} className={input} />
              </Field>
            </div>
          </Panel>
          <Panel>
            <PanelHead title="Save" />
            <div className="space-y-3 px-4 pb-5 sm:px-5">
              <Field label="Passcode" hint={data?.protected ? "SETTINGS_PASSCODE (or INGEST_TOKEN) from Vercel. Remembered on this device." : "No passcode configured (local dev)."}>
                <input type="password" value={code} onChange={(e) => setCode(e.target.value)} className={input} autoComplete="current-password" />
              </Field>
              <div className="flex flex-wrap gap-2">
                <button onClick={() => save()} disabled={busy} className="press rounded-full bg-accent px-4 py-2 text-sm font-medium text-accent-ink disabled:opacity-50">
                  {busy ? "Saving…" : "Save settings"}
                </button>
                <button
                  onClick={() => save({ start_date: isoDateIST() })}
                  disabled={busy}
                  className="press rounded-full border border-line px-4 py-2 text-sm text-ink-2 disabled:opacity-50"
                  title="Equity restarts from your capital; older trades stay in the journal but stop counting"
                >
                  Start fresh from today
                </button>
              </div>
              {f.start_date ? <p className="text-2xs text-dim">Counting trades from {f.start_date}.</p> : null}
              {msg ? <p className={clsx("text-xs", msg.ok ? "text-up" : "text-down")}>{msg.text}</p> : null}
              {data?.updated_at ? <p className="text-2xs text-dim">Last saved {new Date(data.updated_at).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })}</p> : null}
            </div>
            <Explain title="What size of account suits index options?">
              <p>
                With ₹20,000, one NIFTY lot (65 units) of an at-the-money weekly option often costs ₹5,000–₹14,000, and a sensible stop risks ₹800–₹2,000 —
                that&apos;s 4–10% of the account on one trade. Professionals risk 1–2%. So the default here is 5% per trade and 10% per day, which keeps a bad day
                survivable. BANK NIFTY lots usually cost more than ₹20,000 in total, so at this size your account mostly trades NIFTY.
              </p>
              <p>The 9:20 short straddle needs about ₹1.5–2 lakh of margin per lot; it is tracked as a benchmark only.</p>
            </Explain>
          </Panel>
        </div>
      </div>
    </>
  );
}

const input =
  "num w-full rounded-xl border border-line bg-bg-sunk px-3 py-2 text-sm text-ink outline-none focus:border-accent-line focus:ring-2 focus:ring-accent-muted";

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-xs text-ink-2">{label}</span>
      {children}
      {hint ? <span className="text-2xs text-dim">{hint}</span> : null}
    </label>
  );
}
