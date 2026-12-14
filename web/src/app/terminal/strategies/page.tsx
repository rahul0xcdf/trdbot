"use client";
import { useState } from "react";
import { Box, Btn, dirTone, N, Pill, Table, Tip, Unavailable } from "@/components/term/kit";
import { control, useEngine, type Any } from "@/lib/term-data";

export default function Strategies() {
  const { state, reload } = useEngine(false, 20_000);
  const [msg, setMsg] = useState<string | null>(null);
  const lab: Any = state?.lab ?? {};
  const enabled: string[] = state?.settings?.strategies_enabled ?? [];
  const fwd: Any = state?.paper?.forward_stats ?? {};
  const elig = (inst: string) => Object.fromEntries(((state?.instruments?.[inst]?.decision?.eligible ?? []) as Any[]).map((e) => [e.strategy, e]));
  const en = elig("NIFTY");
  const es = elig("SENSEX");
  const ids = Array.from(new Set([...Object.keys(lab), ...Object.keys(en), ...enabled])).sort();
  const toggle = async (id: string, on: boolean) => {
    const r = await control("strategies", { id, enabled: on });
    setMsg(r.ok ? `${id} ${on ? "enabled" : "disabled"} (saved to ${r.data?.saved_to})` : r.data?.error ?? "failed");
    reload();
  };
  if (!state) return <Box title="Strategies"><Unavailable what="No engine state" /></Box>;
  return (
    <div className="space-y-2">
      {msg ? <div className="text-[12px] text-t-warn">{msg}</div> : null}
      <Box title="Strategy library" bodyClass="p-0">
        <Table
          head={["Strategy", "On", <Tip key="v" term="Validation">NIFTY verdict</Tip>, "Trades", "Avg R", "OOS R", "SENSEX verdict", "Trades", "Avg R", "Forward (live) n / R", "Eligible now (NIFTY / SENSEX)", ""]}
          rows={ids.map((id) => {
            const n = lab[id]?.NIFTY ?? {};
            const s = lab[id]?.SENSEX ?? {};
            const f = fwd[id] ?? {};
            const on = enabled.includes(id);
            return [
              <b key="i">{id.replaceAll("_", " ").toLowerCase()}</b>,
              <Pill key="o" tone={on ? "up" : "neutral"}>{on ? "on" : "off"}</Pill>,
              <Pill key="nv" tone={dirTone(n.verdict ?? "UNVALIDATED")}>{n.verdict ?? "UNVALIDATED"}</Pill>,
              <N key="nt" v={n.trades} />, <N key="ne" v={n.expectancy_r} d={2} />, <N key="no" v={n.oos_expectancy_r} d={2} />,
              <Pill key="sv" tone={dirTone(s.verdict ?? "UNVALIDATED")}>{s.verdict ?? "UNVALIDATED"}</Pill>,
              <N key="st" v={s.trades} />, <N key="se" v={s.expectancy_r} d={2} />,
              <span key="f" className="num">{f.trades ?? 0} / {f.net_r ?? "—"}</span>,
              <span key="e" className="block max-w-[22rem] truncate text-t-dim" title={`${en[id]?.why ?? ""} | ${es[id]?.why ?? ""}`}>{en[id]?.eligible ? "✓" : "✗"} / {es[id]?.eligible ? "✓" : "✗"} {en[id]?.eligible ? "" : en[id]?.why}</span>,
              <Btn key="b" onClick={() => toggle(id, !on)} tone={on ? "down" : "up"}>{on ? "disable" : "enable"}</Btn>,
            ];
          })}
        />
      </Box>
      <div className="text-[11px] text-t-faint">
        A strategy is PROMOTED only with ≥ 30 backtest trades AND positive out-of-sample expectancy, ≥ 60% positive walk-forward folds and beating 90% of random-direction runs. REJECTED strategies never become paper trades (decision.block_validation); UNVALIDATED ones may, and every signal shows its verdict. Toggles need the local website (Engine Control).
      </div>
    </div>
  );
}
