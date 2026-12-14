"use client";
import { type ReactNode, useState } from "react";
import { Box, Btn, Pill, Seg, timeIst, Unavailable } from "@/components/term/kit";
import { control, useView, type Any } from "@/lib/term-data";

/** Render the Telegram HTML subset (<b>, <i>, <pre>) safely as React — no raw HTML is injected. */
function TgText({ text }: { text: string }) {
  const out: ReactNode[] = [];
  const re = /<(b|i|pre)>([\s\S]*?)<\/\1>/g;
  let last = 0;
  let m: RegExpExecArray | null;
  const unesc = (s: string) => s.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(unesc(text.slice(last, m.index)));
    const inner = unesc(m[2].replace(/<[^>]+>/g, ""));
    out.push(m[1] === "b" ? <b key={m.index}>{inner}</b> : m[1] === "i" ? <i key={m.index} className="text-t-dim">{inner}</i> : <pre key={m.index} className="num my-1 bg-t-panel-2 p-1.5 text-[11.5px]">{inner}</pre>);
    last = re.lastIndex;
  }
  out.push(unesc(text.slice(last).replace(/<[^>]+>/g, "")));
  return <div className="text-[12.5px] whitespace-pre-wrap">{out}</div>;
}

export default function Reports() {
  const [kind, setKind] = useState<string>("all");
  const r = useView("reports", { kind: kind === "all" ? undefined : kind, limit: 40 }, 60_000);
  const [sel, setSel] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const rows: Any[] = r.data?.rows ?? [];
  const cur = rows.find((x) => x.id === sel) ?? rows[0];
  const gen = async (k: string) => {
    setMsg(`generating ${k}…`);
    const x = await control("report", { kind: k });
    setMsg(x.ok ? `${k}: ${x.data?.sent ? "sent" : "stored"} (${x.data?.chars} chars, ${x.data?.photos} chart(s))` : x.data?.error ?? "failed");
    r.reload();
  };
  return (
    <div className="grid gap-2 xl:grid-cols-[340px_minmax(0,1fr)]">
      <Box title="Reports" bodyClass="p-0 max-h-[78vh] overflow-auto" right={<Seg value={kind} options={["all", "premarket", "opening", "midday", "eod", "weekly", "monthly"].map((k) => ({ value: k, label: k }))} onChange={setKind} />}>
        {r.data?.available === false ? <Unavailable what="Reports" why={r.data.note} /> : rows.map((x) => (
          <button key={x.id} type="button" onClick={() => setSel(x.id)} className="block w-full border-b border-t-line px-2 py-1 text-left text-[12px] hover:bg-t-hover">
            <div className="flex justify-between"><b>{x.kind}</b><Pill tone={x.sent ? "up" : "neutral"}>{x.sent ? "sent" : "stored"}</Pill></div>
            <div className="num text-t-dim">{x.trade_date} · {timeIst(x.t)}</div>
          </button>
        ))}
      </Box>
      <div className="space-y-2">
        <Box title="Generate now (local)" right={msg ? <span className="text-t-warn">{msg}</span> : null}>
          <div className="flex flex-wrap gap-1">{["premarket", "opening", "midday", "eod", "weekly", "monthly"].map((k) => <Btn key={k} onClick={() => gen(k)}>{k}</Btn>)}</div>
        </Box>
        <Box title={cur ? `${cur.kind} · ${cur.trade_date}` : "Report"}>{cur ? <TgText text={cur.text} /> : <Unavailable what="No reports stored yet" />}</Box>
      </div>
    </div>
  );
}
