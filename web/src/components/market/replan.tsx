"use client";
import { useState } from "react";
import { num, timeIST } from "@/lib/format";
import type { Replan, ReplanVersion } from "@/lib/desk-types";
import { Chip, Tag, clsx } from "../ui";

/**
 * The live re-plan in words (modules/replan.py via the live desk): what the
 * plan is now and every time it changed today. Copies the engine's own text;
 * nothing is computed here.
 */

const STATE: Record<string, { label: string; tone: "up" | "down" | "accent" | "neutral" | "info" }> = {
  waiting: { label: "Waiting for a retest", tone: "accent" },
  watching: { label: "Watching structure", tone: "neutral" },
  "in trade": { label: "In a trade", tone: "up" },
  chop: { label: "Choppy — standing aside", tone: "down" },
  done: { label: "No new entries", tone: "neutral" },
};

/** Versions worth listing: structure changes and what the plan did. */
const STEP = new Set(["break", "BOS", "CHoCH", "chop", "entry", "T1 hit", "missed", "+1R"]);
const shown = (v: ReplanVersion) => STEP.has(v.source) || v.status.startsWith("closed");

function badge(v: ReplanVersion): { text: string; tone: "up" | "down" | "accent" | "neutral" } {
  if (v.source === "CHoCH") return { text: `CHoCH ${v.side === "bull" ? "↑" : "↓"}`, tone: "accent" };
  if (v.source === "BOS" || v.source === "break")
    return { text: `${v.source === "BOS" ? "BOS" : "Break"} ${v.side === "bull" ? "↑" : "↓"}`, tone: v.side === "bull" ? "up" : "down" };
  if (v.source === "entry") return { text: "Entry", tone: "up" };
  if (v.source === "chop") return { text: "Chop", tone: "down" };
  if (v.status.startsWith("closed")) return { text: "Exit", tone: "neutral" };
  return { text: v.source, tone: "neutral" };
}

export function ReplanStrip({ replan, label }: { replan: Replan | null | undefined; label: string }) {
  const [open, setOpen] = useState(false);
  if (!replan) return null;
  const st = STATE[replan.state] ?? { label: replan.state, tone: "neutral" as const };
  const steps = replan.versions.filter(shown);
  const trend = replan.trend > 0 ? "up" : replan.trend < 0 ? "down" : "not set";
  return (
    <div className="border-b border-line px-3.5 py-2.5 sm:px-4">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="eyebrow">Live plan · {label}</span>
        <Chip tone={st.tone}>{st.label}</Chip>
        <span className="text-dim">
          15-min trend <span className={clsx(replan.trend > 0 ? "text-up" : replan.trend < 0 ? "text-down" : "text-ink-2")}>{trend}</span>
        </span>
        <span className="ml-auto flex items-center gap-1.5 text-2xs text-dim">
          <Tag kind="engine">rules</Tag> {timeIST(replan.as_of)}
        </span>
      </div>
      {replan.summary ? <p className="mt-1.5 text-sm text-ink-2">{replan.summary}</p> : null}
      {steps.length ? (
        <>
          <button onClick={() => setOpen((o) => !o)} className="press mt-1.5 text-2xs text-accent hover:underline">
            {open ? "Hide" : "Show"} today&apos;s plan changes ({steps.length})
          </button>
          {open ? (
            <ol className="mt-2 flex flex-col gap-1.5">
              {steps.map((v, i) => {
                const b = badge(v);
                return (
                  <li key={`${v.t_from}${i}`} className="grid grid-cols-[64px_76px_1fr] items-start gap-2 text-xs">
                    <span className="num whitespace-nowrap text-dim">{timeIST(v.t_from).replace(/^0/, "")}</span>
                    <span>
                      <Chip tone={b.tone}>{b.text}</Chip>
                    </span>
                    <span className="text-ink-2">
                      {v.note ?? v.text}
                      {v.status === "no room" || v.status === "too late" ? <span className="text-dim"> · levels drawn faded</span> : null}
                      {v.trigger != null && v.source !== "chop" && !v.status.startsWith("closed") ? (
                        <span className="num block text-2xs text-dim">
                          trigger {num(v.trigger, 0)} · stop {num(v.stop, 0)} · T1 {num(v.t1, 0)}
                          {v.t2 != null ? ` · T2 ${num(v.t2, 0)}` : ""}
                          {v.flip != null ? ` · flips beyond ${num(v.flip, 0)}` : ""}
                        </span>
                      ) : null}
                    </span>
                  </li>
                );
              })}
            </ol>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
