"use client";
import { Box, fmt, N, Pill, Table, timeIst, Tip, Unavailable, dateTimeIst } from "@/components/term/kit";
import { TermChart } from "@/components/term/TermChart";
import { useEngine, useTermPrefs, type Any } from "@/lib/term-data";

const TFS = ["1mo", "1w", "1d", "4h", "1h", "15m", "5m"];
const tone = (l?: string) => (l === "BULLISH" ? "up" : l === "BEARISH" ? "down" : "neutral");

export default function Structure() {
  const { instrument } = useTermPrefs();
  const { state } = useEngine(true, 30_000, instrument);
  const s: Any = state?.instruments?.[instrument];
  if (!s) return <Box title="Market structure"><Unavailable what="No engine state" why="start the engine" /></Box>;
  const st = s.structure ?? {};
  return (
    <div className="grid gap-2 xl:grid-cols-[minmax(0,1fr)_420px]">
      <div className="space-y-2">
        <Box title={`${instrument} · 4H map (confirmed swings, trendlines, zones)`} bodyClass="p-0">
          <TermChart inst={s} tf="4h" layers={{ zones: true, levels: true, liquidity: true, structure: true, profile: true, vwap: false, ema: false, setup: false, fills: false }} height={460} />
        </Box>
        <Box title="Multi-timeframe structure" bodyClass="p-0">
          <Table
            head={["TF", "Role", "Trend", "Strength", <Tip key="p" term="Protected" text="A close beyond this level would flip the trend (its invalidation).">Protected</Tip>, <Tip key="r" term="Resume" text="A close beyond this level continues the trend (the next BOS trigger).">Resume</Tip>, "Read"]}
            rows={TFS.filter((tf) => st[tf]).map((tf) => {
              const row = (s.mtf?.rows ?? []).find((r: Any) => r.tf === tf) ?? {};
              return [<b key="t" className="num">{tf.toUpperCase()}</b>, row.role ?? "", <Pill key="l" tone={tone(st[tf].label)}>{st[tf].label}</Pill>, st[tf].strength, <N key="p" v={st[tf].protected} />, <N key="r" v={st[tf].resume} />, <span key="w" className="block max-w-md truncate" title={st[tf].words}>{st[tf].words}</span>];
            })}
          />
          <div className="border-t border-t-line px-2 py-1 text-[11px] text-t-dim">{s.mtf?.agreement}</div>
        </Box>
      </div>
      <div className="space-y-2">
        {["4h", "1h", "15m"].map((tf) => (
          <Box key={tf} title={`${tf.toUpperCase()} — BOS / CHoCH and confirmed swings`} bodyClass="p-0 max-h-72 overflow-auto">
            {!st[tf] ? (
              <Unavailable what="No structure" />
            ) : (
              <>
                <Table
                  head={[<Tip key="e" term="BOS">Event</Tip>, "Dir", "Level", "Time"]}
                  rows={(st[tf].events ?? []).slice(-8).reverse().map((e: Any) => [<Tip key="k" term={e.kind}>{e.kind}</Tip>, <span key="d" className={e.dir === "up" ? "text-t-up" : "text-t-down"}>{e.dir}</span>, <N key="l" v={e.level} />, <span key="t" className="num">{dateTimeIst(e.t)}</span>])}
                />
                <Table
                  head={["Swing", "Label", "Price", "Confirmed"]}
                  rows={(st[tf].pivots ?? []).filter((p: Any) => !p.seed).slice(-8).reverse().map((p: Any) => [p.kind === "H" ? "high" : "low", p.label ?? "", <N key="p" v={p.price} />, <span key="c" className="num">{dateTimeIst(p.confirmed_t ?? p.t)}</span>])}
                />
              </>
            )}
          </Box>
        ))}
        <Box title="4H trendlines">
          {Object.keys(s.trendlines ?? {}).length ? (
            Object.entries(s.trendlines as Record<string, Any>).map(([side, t]) => (
              <div key={side} className="text-[12px]">
                <b className={side === "support" ? "text-t-up" : "text-t-down"}>{side}</b> — now <span className="num">{fmt(t.now)}</span>, next bar <span className="num">{fmt(t.next)}</span>, {t.touches} touches{t.broken ? ", broken" : ""}
              </div>
            ))
          ) : (
            <Unavailable what="No valid trendline" why="needs ≥ 3 touches and no close through it" />
          )}
          <div className="mt-1 text-[11px] text-t-faint">as of {timeIst(s.t)} IST · confirmed pivots only (no look-ahead)</div>
        </Box>
      </div>
    </div>
  );
}
