"use client";
import { Box, fmt, HBars, KV, MiniLine, Tip, Unavailable } from "@/components/term/kit";
import { useEngine, useTermPrefs, type Any } from "@/lib/term-data";

function Profile({ p, title }: { p: Any; title: string }) {
  if (!p || !p.bins?.length) return <Box title={title}><Unavailable what="No profile" why="no closed candles for this period" /></Box>;
  const marks = [
    p.poc != null && { y: p.poc, label: `POC ${fmt(p.poc)}`, tone: "warn" as const },
    p.vah != null && { y: p.vah, label: `VAH ${fmt(p.vah)}`, tone: "info" as const },
    p.val != null && { y: p.val, label: `VAL ${fmt(p.val)}`, tone: "info" as const },
  ].filter(Boolean) as { y: number; label: string; tone: "warn" | "info" }[];
  return (
    <Box title={title} right={<span className="text-t-dim">{p.volume_source}</span>}>
      <HBars rows={p.bins.map((b: number[]) => ({ y: b[0], v: b[1], tone: (p.hvn ?? []).some((h: Any) => Math.abs(h.lo - b[0]) < 1e-6) ? "warn" : "neutral" }))} mark={marks} height={260} />
      <KV k="POC" tip="POC" v={<span className="num">{fmt(p.poc)}</span>} />
      <KV k="Value area" tip="VAH" v={<span className="num">{fmt(p.val)} – {fmt(p.vah)}</span>} />
      <KV k="HVN" tip="HVN" v={<span className="num">{(p.hvn ?? []).map((h: Any) => fmt(h.price)).join(", ") || "—"}</span>} />
      <KV k="LVN" tip="LVN" v={<span className="num">{(p.lvn ?? []).map((h: Any) => fmt(h.price)).join(", ") || "—"}</span>} />
      <div className="mt-1 text-[11px] text-t-faint">{p.label} · {p.bars} bars · bin {p.step} pts · {p.note}</div>
    </Box>
  );
}

export default function VolumeProfile() {
  const { instrument } = useTermPrefs();
  const { state } = useEngine(false, 20_000, instrument);
  const s: Any = state?.instruments?.[instrument];
  const pr = s?.profile;
  if (!pr) return <Box title="Volume profile"><Unavailable what="No profile yet" why="the engine publishes it with each analysis" /></Box>;
  return (
    <div className="space-y-2">
      <div className="text-[12px] text-t-dim">
        Volume source is always labelled: <b>real</b> = traded volume; <b>proxy</b> = ETF volume (shape only); <b>time</b> = no volume (each bar weighs the same). The index itself has no traded volume.
      </div>
      <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-4">
        <Profile p={pr.session} title="Today (developing)" />
        <Profile p={pr.previous} title="Previous session" />
        <Profile p={pr.composite} title="Composite (5 sessions)" />
        <Profile p={pr.anchored} title="Anchored (last 1H swing)" />
      </div>
      <Box title="Developing POC today" tip="POC">
        {pr.developing_poc?.length ? <MiniLine data={pr.developing_poc} height={90} tone="warn" yFmt={(v) => fmt(v)} /> : <Unavailable what="No session bars yet" />}
      </Box>
      <div className="text-[11px] text-t-faint"><Tip term="HVN" /> · <Tip term="LVN" /> · <Tip term="VAH" /> · <Tip term="VAL" /></div>
    </div>
  );
}
