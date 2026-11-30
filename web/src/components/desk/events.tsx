"use client";
import { useState } from "react";
import { useDesk } from "@/lib/client";
import type { ImpactEvent } from "@/lib/desk-types";
import { Chip, Empty, Explain, Panel, PanelHead, Segmented, Tag, clsx } from "../ui";

const fmtDay = (d: string) => new Date(d + "T12:00:00+05:30").toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short" });

function Reaction({ e }: { e: ImpactEvent }) {
  const r = e.reaction;
  if (!r) return null;
  const pc = (x: number) => <span className={x >= 0 ? "text-up" : "text-down"}>{`${x > 0 ? "+" : ""}${x.toFixed(2)}%`}</span>;
  if ("change_pct" in r) {
    return (
      <span className="num text-xs">
        {e.symbol}: {pc(r.change_pct)} (gap {pc(r.gap_pct)}) on {fmtDay(r.date)}
      </span>
    );
  }
  return (
    <span className="num text-xs">
      {r.nifty ? <>NIFTY {pc(r.nifty.change_pct)} </> : null}
      {r.bank ? <>· BANK NIFTY {pc(r.bank.change_pct)} </> : null}
      {r.nifty ? <>on {fmtDay(r.nifty.date)}</> : null}
    </span>
  );
}

function labels(type: string): [string, string] {
  if (type.startsWith("expiry")) return ["Usually:", "Risk:"];
  if (type.startsWith("results")) return ["If results beat:", "If they miss:"];
  if (type === "rbi" || type.startsWith("fomc")) return ["If dovish:", "If hawkish:"];
  if (type === "holiday") return ["", ""];
  return ["If better than expected:", "If worse than expected:"];
}

function EventRow({ e }: { e: ImpactEvent }) {
  const [good, bad] = labels(e.type);
  return (
    <li className="px-4 py-3 sm:px-5">
      <div className="flex flex-wrap items-center gap-2">
        <Chip tone={e.impact === "HIGH" ? "down" : e.impact === "MEDIUM" ? "accent" : "neutral"}>{e.impact}</Chip>
        <span className="text-sm font-medium">{e.event}</span>
        {e.est ? <span className="text-2xs text-dim">(date to verify)</span> : null}
        <span className="ml-auto text-2xs text-dim">
          {fmtDay(e.date)}
          {e.time ? ` · ${e.time}` : ""}
        </span>
      </div>
      <div className="mt-1.5 flex flex-wrap gap-1.5">
        {e.affects.map((a) => (
          <span key={a} className="rounded-full border border-line px-2 py-0.5 text-2xs text-ink-2">
            {a}
          </span>
        ))}
      </div>
      {e.note ? <p className="mt-1 text-2xs text-dim">{e.symbol} is {e.note}.</p> : null}
      {e.status === "released" ? (
        <div className="mt-2 rounded-xl border border-line bg-card-2 p-2.5">
          <div className="text-2xs tracking-wider text-dim uppercase">Outcome</div>
          {e.verdict ? <p className="text-sm text-ink">{e.verdict}</p> : null}
          <Reaction e={e} />
          {e.headlines?.length ? (
            <ul className="mt-1.5 space-y-0.5">
              {e.headlines.map((h) => (
                <li key={h.title} className="text-xs text-ink-2">
                  {h.link ? (
                    <a href={h.link} target="_blank" rel="noreferrer" className="hover:text-accent">
                      {h.title}
                    </a>
                  ) : (
                    h.title
                  )}{" "}
                  <span className="text-dim">· {h.source}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-1 text-2xs text-dim">No matching headline in the market feeds yet.</p>
          )}
        </div>
      ) : e.type === "holiday" ? null : (
        <div className="mt-2 grid gap-2 text-xs sm:grid-cols-2">
          <div className="rounded-xl border border-[#9cc29a33] bg-up-muted/30 p-2">
            <span className="text-up">{good}</span> <span className="text-ink-2">{e.if_better}</span>
          </div>
          <div className="rounded-xl border border-[#e58c7a33] bg-down-muted/30 p-2">
            <span className="text-down">{bad}</span> <span className="text-ink-2">{e.if_worse}</span>
          </div>
        </div>
      )}
      {e.caution ? <p className="mt-1.5 text-2xs text-dim">Trading note: {e.caution}</p> : null}
    </li>
  );
}

export function EventImpact() {
  const { desk, loaded } = useDesk();
  const ev = desk?.events;
  const [tab, setTab] = useState<"today" | "upcoming" | "recent">("today");
  const list = ev ? ev[tab] : [];
  return (
    <Panel>
      <PanelHead
        title="Event impact"
        sub="What each announcement can move, and what happened once it was out"
        right={
          <>
            <Segmented
              size="xs"
              value={tab}
              onChange={setTab}
              options={[
                { value: "today", label: `Today${ev?.today.length ? ` (${ev.today.length})` : ""}` },
                { value: "upcoming", label: "Upcoming" },
                { value: "recent", label: "Results / outcomes" },
              ]}
            />
            <Tag kind="engine">event_impact.py</Tag>
          </>
        }
      />
      {!ev ? (
        <Empty title={loaded ? "The live desk hasn't published events yet." : "Loading…"} />
      ) : list.length ? (
        <ul className={clsx("divide-y divide-line border-t border-line")}>
          {list.map((e, i) => (
            <EventRow key={`${e.date}${e.event}${i}`} e={e} />
          ))}
        </ul>
      ) : (
        <Empty title={tab === "today" ? "No scheduled market-moving events today." : tab === "recent" ? "Nothing released in the last few days." : "Nothing scheduled."} />
      )}
      <Explain>
        <p>
          <b>Affects</b> lists what usually moves first (an RBI decision hits BANK NIFTY before NIFTY). The <b>if better / if worse</b> playbook is the usual
          direction of the reaction — the size depends on how big the surprise is versus expectations, which is why the first 15–30 minutes after a release are
          the most dangerous time to buy options.
        </p>
        <p>
          <b>Outcome</b> shows how the market actually took it: the index (or the stock, for results) on the session that priced the news, plus the headlines that
          reported it. Events after 3:30 PM are priced at the next day&apos;s open — watch GIFT Nifty.
        </p>
      </Explain>
    </Panel>
  );
}
