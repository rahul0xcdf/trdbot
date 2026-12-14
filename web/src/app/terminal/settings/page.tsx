"use client";
import { useEffect, useState } from "react";
import { Box, Btn, KV, Pill, Unavailable } from "@/components/term/kit";
import { control, type Any } from "@/lib/term-data";

type Field = { key: string; label: string; kind: "num" | "bool" | "time"; get: (c: Any) => unknown; help?: string };

const RISK: Field[] = [
  { key: "risk.capital", label: "Paper capital (₹)", kind: "num", get: (c) => c.risk?.capital },
  { key: "risk.risk_pct", label: "Risk per trade (% of capital)", kind: "num", get: (c) => c.risk?.risk_pct },
  { key: "risk.max_daily_loss_pct", label: "Max daily loss (%)", kind: "num", get: (c) => c.risk?.max_daily_loss_pct, help: "trips the daily circuit breaker" },
  { key: "risk.max_trades_per_day", label: "Max trades per day", kind: "num", get: (c) => c.risk?.max_trades_per_day },
  { key: "risk.max_consecutive_losses", label: "Max losses in a row", kind: "num", get: (c) => c.risk?.max_consecutive_losses },
  { key: "risk.max_open_positions", label: "Max open positions", kind: "num", get: (c) => c.risk?.max_open_positions },
  { key: "risk.max_exposure_pct", label: "Max premium per position (%)", kind: "num", get: (c) => c.risk?.max_exposure_pct },
  { key: "risk.max_portfolio_exposure_pct", label: "Max premium, all positions (%)", kind: "num", get: (c) => c.risk?.max_portfolio_exposure_pct },
  { key: "risk.min_rr", label: "Minimum R:R to first obstacle", kind: "num", get: (c) => c.risk?.min_rr },
  { key: "risk.slippage_per_unit", label: "Slippage per fill (premium pts)", kind: "num", get: (c) => c.risk?.slippage_per_unit },
  { key: "paper.partial_at_t1", label: "Book half at T1 (≥ 2 lots)", kind: "bool", get: (c) => c.paper?.partial_at_t1 },
  { key: "paper.breakeven_at_r", label: "Stop to entry at +R", kind: "num", get: (c) => c.paper?.breakeven_at_r },
  { key: "options.allow_expiry_day", label: "Allow expiring-today contracts", kind: "bool", get: (c) => c.allow_expiry_day, help: "off: next week's expiry is used on expiry days" },
  { key: "decision.block_losing_min_trades", label: "Also block strategies losing over ≥ N backtest trades (0 = off)", kind: "num", get: (c) => c.overrides?.["decision.block_losing_min_trades"] ?? 0 },
];
const TG: Field[] = [
  { key: "telegram.enabled", label: "Telegram enabled", kind: "bool", get: (c) => c.telegram?.enabled },
  { key: "telegram.charts", label: "Attach chart images", kind: "bool", get: (c) => c.overrides?.["telegram.charts"] ?? true },
  { key: "telegram.thresholds.zone_min_score", label: "Zone alert: minimum zone score", kind: "num", get: (c) => c.thresholds?.zone_min_score },
  { key: "telegram.thresholds.zone_near_atr", label: "Zone alert: within × daily ATR", kind: "num", get: (c) => c.thresholds?.zone_near_atr },
  { key: "telegram.thresholds.iv_change_pts", label: "IV alert: change since first snapshot (pts)", kind: "num", get: (c) => c.thresholds?.iv_change_pts },
  { key: "telegram.thresholds.oi_change_pct", label: "OI alert: change (% of strike OI)", kind: "num", get: (c) => c.thresholds?.oi_change_pct },
  { key: "telegram.thresholds.max_alerts_per_day", label: "Max WATCH alerts per day", kind: "num", get: (c) => c.thresholds?.max_alerts_per_day },
];

function Row({ f, cfg, onSaved }: { f: Field; cfg: Any; onSaved: (m: string) => void }) {
  const cur = f.get(cfg);
  const [v, setV] = useState<string>(cur == null ? "" : String(cur));
  const [busy, setBusy] = useState(false);
  useEffect(() => setV(cur == null ? "" : String(cur)), [cur]);
  const save = async (val: unknown) => {
    setBusy(true);
    const r = await control("config", { key: f.key, value: val });
    setBusy(false);
    onSaved(r.ok ? `${f.key} saved to ${r.data?.saved_to}; engine reloaded` : `${f.key}: ${r.data?.error ?? "failed"}`);
  };
  return (
    <div className="flex items-center justify-between gap-2 border-b border-t-line/60 py-1 text-[12px]">
      <span>{f.label}{f.help ? <span className="text-t-faint"> — {f.help}</span> : null}</span>
      {f.kind === "bool" ? (
        <Btn busy={busy} tone={cur ? "up" : "neutral"} onClick={() => save(!cur)}>{cur ? "on" : "off"}</Btn>
      ) : (
        <span className="flex gap-1">
          <input value={v} onChange={(e) => setV(e.target.value)} className="num w-28 border border-t-line-2 bg-t-bg px-1.5 py-0.5 text-right" inputMode="decimal" />
          <Btn busy={busy} disabled={v === String(cur ?? "")} onClick={() => save(Number(v))}>save</Btn>
        </span>
      )}
    </div>
  );
}

export default function Settings() {
  const [cfg, setCfg] = useState<Any | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const load = async () => {
    try {
      const r = await fetch("/api/control/config_get", { cache: "no-store" });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error ?? "unavailable");
      setCfg(j);
      setErr(null);
    } catch (e) {
      setErr((e as Error).message);
    }
  };
  useEffect(() => {
    load();
  }, []);
  if (err) return <Box title="Settings"><Unavailable what="Settings need the local website and the engine supervisor" why={err} /></Box>;
  if (!cfg) return <div className="p-3 text-t-dim">Loading…</div>;
  const saved = (m: string) => {
    setMsg(m);
    load();
  };
  return (
    <div className="space-y-2">
      {msg ? <div className="text-[12px] text-t-warn">{msg}</div> : null}
      <div className="grid gap-2 xl:grid-cols-2">
        <Box title="Money & risk (paper)">{RISK.map((f) => <Row key={f.key} f={f} cfg={cfg} onSaved={saved} />)}</Box>
        <div className="space-y-2">
          <Box title="Telegram">{TG.map((f) => <Row key={f.key} f={f} cfg={cfg} onSaved={saved} />)}</Box>
          <Box title="Telegram alert kinds">
            {Object.entries((cfg.alerts ?? {}) as Record<string, boolean>).map(([k, on]) => (
              <Row key={k} f={{ key: `telegram.alerts.${k}`, label: k, kind: "bool", get: () => on }} cfg={cfg} onSaved={saved} />
            ))}
          </Box>
        </div>
      </div>
      <Box title="Engine">
        <KV k="Provider" v={cfg.provider} />
        <KV k="Instruments" v={(cfg.instruments ?? []).join(", ")} />
        <KV k="Cycle" v={`${cfg.cycle_seconds}s`} />
        <KV k="Blocked backtest verdicts" v={(cfg.block_validation ?? []).map((x: string) => <Pill key={x} tone="down">{x}</Pill>)} />
        <KV k="Overrides saved from the website" v={<span className="num">{Object.keys(cfg.overrides ?? {}).length}</span>} />
        <div className="mt-1 text-[11px] text-t-faint">Every change is validated by the engine before it is saved (Neon ops.system_config, or the local override file when the database is down) and audited. Provider, secrets and instruments of record are changed with `./trdbot setup`.</div>
      </Box>
    </div>
  );
}
