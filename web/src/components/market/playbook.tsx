"use client";
import type { Playbook, PlaybookCase, PlaybookGroup, StockRadar } from "@/lib/stock-types";
import { Chip, Empty, Explain, Panel, PanelHead, Tag, clsx } from "../ui";

/**
 * The event playbook (modules/event_playbook.py): dated announcements, what to
 * focus on, and which liquid F&O stocks usually go up / down per outcome.
 * Copies the engine's words; nothing is computed here.
 */

const when = (iso: string, time: string | null) => {
  const d = new Date(`${iso}T12:00:00+05:30`).toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short" });
  const t = (time ?? "").replace(" IST", "").replace(/\s*\(.*?\)/, "");
  return t && t.length <= 12 ? `${d} · ${t}` : d;
};

const LIKELY_TONE = { likely: "accent", possible: "neutral", unlikely: "neutral" } as const;

function Names({ groups, side, onOpen, has }: { groups: PlaybookGroup[]; side: "up" | "down"; onOpen: (s: string) => void; has: (s: string) => boolean }) {
  if (!groups.length) return null;
  return (
    <div className="mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs">
      <span className={clsx("font-semibold", side === "up" ? "text-up" : "text-down")}>{side === "up" ? "↑ Up" : "↓ Down"}</span>
      {groups.map((g) => (
        <span key={g.theme + g.label} className="inline-flex flex-wrap items-baseline gap-1">
          {g.label && g.theme !== "stock" ? <span className="text-dim">{g.label}:</span> : null}
          {g.stocks.map((s, i) => (
            <span key={s}>
              {has(s) ? (
                <button onClick={() => onOpen(s)} className="press font-medium text-ink hover:underline">
                  {s}
                </button>
              ) : (
                <span className="font-medium text-ink-2">{s}</span>
              )}
              {i < g.stocks.length - 1 ? <span className="text-dim">,</span> : null}
            </span>
          ))}
        </span>
      ))}
    </div>
  );
}

function Case({ c, onOpen, has }: { c: PlaybookCase; onOpen: (s: string) => void; has: (s: string) => boolean }) {
  return (
    <li className="py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium text-ink">If {/^.[A-Z]/.test(c.name) ? c.name : c.name.charAt(0).toLowerCase() + c.name.slice(1)}</span>
        {c.likely ? <Chip tone={LIKELY_TONE[c.likely]}>{c.likely}</Chip> : null}
      </div>
      <p className="mt-0.5 text-xs leading-snug text-ink-2">{c.summary}</p>
      <Names groups={c.up} side="up" onOpen={onOpen} has={has} />
      <Names groups={c.down} side="down" onOpen={onOpen} has={has} />
    </li>
  );
}

export function PlaybookTab({ r, onOpen }: { r: StockRadar; onOpen: (s: string) => void }) {
  const pb: Playbook | null | undefined = r.playbook;
  const has = (s: string) => !!r.stocks[s];
  if (!pb || (!pb.events.length && !pb.stories.length))
    return (
      <Panel>
        <Empty title="No dated events in the next two weeks.">The playbook refreshes with every stock scan.</Empty>
      </Panel>
    );
  return (
    <>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:gap-5">
        {pb.events.map((e) => (
          <Panel key={e.id}>
            <PanelHead
              title={e.event.replace(/\s*\(.*?\)/, "")}
              sub={
                <span className="flex flex-wrap items-center gap-2">
                  <span className="num">{when(e.date, e.time)}</span>
                  {e.est ? <span className="text-dim">estimated date</span> : null}
                </span>
              }
              right={<Chip tone={e.impact === "HIGH" ? "down" : e.impact === "MEDIUM" ? "accent" : "neutral"}>{e.impact.toLowerCase()} impact</Chip>}
            />
            <div className="px-4 pb-3 sm:px-5">
              <p className="text-xs text-ink-2">
                <span className="font-medium text-ink">Focus: </span>
                {e.focus}
              </p>
              {e.expect ? (
                <p className="mt-1.5 text-xs text-ink-2">
                  <span className="font-medium text-accent">Market expects: </span>
                  {e.expect}
                </p>
              ) : null}
              <ul className="mt-1 divide-y divide-line">
                {e.cases.map((c) => (
                  <Case key={c.name} c={c} onOpen={onOpen} has={has} />
                ))}
              </ul>
            </div>
          </Panel>
        ))}
      </div>
      {pb.stories.length ? (
        <Panel>
          <PanelHead title="Developing stories" sub="If these are announced — AI read of the week's headlines, not backtested" right={<Tag kind="engine">{pb.model ?? "AI"}</Tag>} />
          <div className="grid grid-cols-1 gap-x-6 px-4 pb-3 sm:px-5 lg:grid-cols-2">
            {pb.stories.map((s) => (
              <div key={s.topic} className="border-t border-line py-2.5">
                <p className="text-sm font-medium text-ink">
                  {s.topic}
                  {s.when ? <span className="ml-2 text-xs font-normal text-dim">{s.when}</span> : null}
                </p>
                {s.focus ? <p className="mt-0.5 text-xs text-ink-2">{s.focus}</p> : null}
                <ul className="divide-y divide-line">
                  {s.cases.map((c) => (
                    <Case key={c.name} c={c} onOpen={onOpen} has={has} />
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </Panel>
      ) : null}
      <Explain title="How to use the playbook">
        <p>
          Dates come from official calendars (RBI, Fed, data releases) and NSE&apos;s board-meeting list; &quot;estimated&quot; dates follow the usual release day. Each
          outcome lists the sectors that have usually moved that way, with their most-traded F&amp;O stocks — the usual direction, not a forecast of size.
          {pb.ai
            ? " “Likely / possible / unlikely” is an AI read of this week's headlines; blank means the news gave no clear read."
            : " No AI read this time, so no outcome is marked likely — check the news on the day."}{" "}
          Around the announcement, option premiums jump and then collapse (IV crush): wait for the first 15–30 minutes and trade the chart&apos;s reaction, not the
          headline.
        </p>
      </Explain>
    </>
  );
}
