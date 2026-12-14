"use client";
import { Box, Pill, Table, timeIst, Unavailable } from "@/components/term/kit";
import { useView, type Any } from "@/lib/term-data";

export default function News() {
  const v = useView("news", { limit: 120 }, 120_000);
  const news = v.data?.news;
  const ev = v.data?.events;
  return (
    <div className="grid gap-2 xl:grid-cols-[minmax(0,1fr)_420px]">
      <Box title="Market news — facts as reported" bodyClass="p-0 max-h-[80vh] overflow-auto">
        {news?.available === false ? <Unavailable what="News" why={news.note} /> : (
          <Table
            head={["Published", "Source", "Category", "Headline", "Impact", "Reading"]}
            rows={(news?.rows ?? []).map((n: Any) => [<span key="t" className="num">{n.published_at ? `${String(n.published_at).slice(5, 10)} ${timeIst(n.published_at)}` : "—"}</span>, n.source, <Pill key="c">{n.category}</Pill>, <span key="h" className="block max-w-2xl truncate" title={n.headline}>{n.headline}</span>, n.impact ?? "—", <span key="r" className="text-t-dim">{n.interpretation ?? n.classification}</span>])}
          />
        )}
        <div className="border-t border-t-line px-2 py-1 text-[11px] text-t-faint">Headlines are stored exactly as published. The engine does not invent a bullish / bearish reading: items stay &quot;unclassified&quot; unless evidence supports a classification.</div>
      </Box>
      <Box title="Upcoming events & volatility risk" bodyClass="p-0 max-h-[80vh] overflow-auto">
        {ev?.available === false ? <Unavailable what="Events" why={ev.note} /> : (ev?.rows ?? []).length ? (
          <Table head={["Date", "Event", "Impact", "Source"]} rows={(ev?.rows ?? []).map((e: Any) => [String(e.d).slice(0, 10), e.title, <Pill key="i" tone={e.impact === "HIGH" ? "down" : e.impact === "MEDIUM" ? "warn" : "neutral"}>{e.impact ?? "—"}</Pill>, e.source])} />
        ) : <Unavailable what="No events stored" why="the pre-market report stores the event calendar each morning" />}
      </Box>
    </div>
  );
}
