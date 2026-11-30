"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { useDesk, useLab } from "@/lib/client";
import type { LabReport, LabRow, LeaderRow, PaperDesk } from "@/lib/desk-types";
import { dateIST, num } from "@/lib/format";
import { Stat } from "../desk/panels";
import { Chip, Empty, Explain, Fresh, PageHeader, Panel, PanelHead, Segmented, Tag, clsx } from "../ui";

const rs = (x: number | null | undefined) => (x == null ? "—" : `${x > 0 ? "+" : x < 0 ? "−" : ""}₹${num(Math.abs(x), 0)}`);
const tcls = (x: number | null | undefined) => (x == null || Math.abs(x) < 1 ? "text-dim" : x > 0 ? "text-up" : "text-down");

type Basis = "all" | "fit";

export function ReportView() {
  const { lab, loading } = useLab();
  const { desk } = useDesk();
  const paper = desk?.paper as PaperDesk | undefined;
  const [basis, setBasis] = useState<Basis>("all");
  return (
    <>
      <PageHeader
        kicker="Strategy report"
        title="Which strategy works in this market"
        right={
          <div className="flex flex-wrap items-center gap-2">
            {lab ? <Fresh at={lab.generated_at} label="Lab run" staleAfterMin={36 * 60} /> : null}
            {desk ? <Fresh at={desk.generated_at} label="Live desk" staleAfterMin={desk.mode === "live" ? 6 : 24 * 60} /> : null}
          </div>
        }
      >
        Nine strategies — the setups Indian retail traders run most, plus this desk&apos;s own — compared on the same market, the same money rules and the same costs.
        Two sources: the <b>live forward test</b> (real-time paper trades, the true verdict, grows every day) and the <b>recent-market check</b> (the last{" "}
        {lab?.session_dates?.length ?? 40} sessions replayed through the identical rules).
      </PageHeader>
      <div className="flex flex-col gap-4 lg:gap-5">
        {lab ? <Findings lab={lab} paper={paper} /> : null}
        <LiveBoard rows={paper?.leaderboard ?? []} since={paper?.settings?.start_date} />
        {!lab ? (
          <Panel>
            <PanelHead title="Recent-market check" />
            <Empty title={loading ? "Loading…" : "The strategy lab hasn't run yet."}>
              It runs automatically after the market closes (Live Desk, leg 2). To run it now: GitHub → Actions → Live Desk → Run workflow → leg = lab.
            </Empty>
          </Panel>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-3">
              <h2 className="text-xl font-semibold tracking-tight">Recent-market check · last {lab.session_dates?.length ?? 0} sessions</h2>
              <Segmented
                size="xs"
                value={basis}
                onChange={setBasis}
                options={[
                  { value: "all", label: "Strategy (every signal, 1 lot)" },
                  { value: "fit", label: `Your ₹${num(lab.capital, 0)} account` },
                ]}
              />
            </div>
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] lg:gap-5">
              <NetBars rows={lab.strategies} basis={basis} />
              <Regime lab={lab} />
            </div>
            <LabTable rows={lab.strategies} basis={basis} />
            <Curves lab={lab} />
            <StrategyCards rows={lab.strategies} />
            <Panel>
              <PanelHead title="How this was measured" />
              <p className="px-4 pb-3 text-sm text-ink-2 sm:px-5">{lab.method}</p>
              <ul className="space-y-1 px-4 pb-5 text-xs text-dim sm:px-5">
                <li>• Every strategy decides on closed 5-minute candles only; the 4H map for each day uses only candles that closed before that day.</li>
                <li>• Same money rules for all: 1 lot, one trade at a time, max trades per day, entries 9:30–2:30, square-off 3:15, identical costs.</li>
                <li>• &quot;Your account&quot; counts only trades whose cost and risk fit your Settings; the rest still count in the strategy&apos;s 1-lot record.</li>
                <li>• A short window — especially one that was mostly one kind of market — can flatter or punish a style. The regime split shows that bias.</li>
                <li>• This is a research and paper-trading tool, not investment advice.</li>
              </ul>
            </Panel>
          </>
        )}
      </div>
    </>
  );
}

/* ── Findings ────────────────────────────────────────────────────────────── */

function Findings({ lab, paper }: { lab: LabReport; paper?: PaperDesk }) {
  const live = (paper?.leaderboard ?? []).filter((r) => (r.all?.trades ?? 0) > 0);
  const liveBest = live[0];
  return (
    <Panel>
      <PanelHead title="The verdict" sub={lab.session_dates?.length ? `Lab: ${dateIST(lab.session_dates[0])} – ${dateIST(lab.session_dates.at(-1))}` : undefined} right={<Tag kind="engine">lab.py</Tag>} />
      <div className="grid gap-3 px-4 pb-4 sm:grid-cols-2 sm:px-5 lg:grid-cols-3">
        {lab.findings.map((f) => (
          <div
            key={f.title}
            className={clsx(
              "rounded-2xl border p-3.5",
              f.tone === "up" ? "border-[#9cc29a40] bg-up-muted/40" : f.tone === "down" ? "border-[#e58c7a40] bg-down-muted/40" : "border-line bg-card-2",
            )}
          >
            <div className="text-sm font-semibold">{f.title}</div>
            <p className="mt-1 text-xs leading-relaxed text-ink-2">{f.text}</p>
          </div>
        ))}
        {liveBest ? (
          <div className="rounded-2xl border border-accent-line bg-accent-muted p-3.5">
            <div className="text-sm font-semibold text-accent">Live forward test leader</div>
            <p className="mt-1 text-xs leading-relaxed text-ink-2">
              {liveBest.name}: {rs(liveBest.all.net)} over {liveBest.all.trades} live trades ({liveBest.all.win_rate ?? 0}% winners). The live record is the one that
              counts — give it 20+ trades before trusting it.
            </p>
          </div>
        ) : null}
      </div>
    </Panel>
  );
}

/* ── Live leaderboard (compact) ──────────────────────────────────────────── */

function LiveBoard({ rows, since }: { rows: LeaderRow[]; since?: string | null }) {
  const any = rows.some((r) => (r.all?.trades ?? 0) > 0);
  return (
    <Panel>
      <PanelHead
        title="Live forward test"
        sub={`Real-time paper trades${since ? ` since ${since}` : ""} — every signal, 1 lot`}
        right={
          <Link href="/paper" className="text-xs text-accent hover:text-accent-hi">
            Open the books →
          </Link>
        }
      />
      {!rows.length ? (
        <Empty title="The live desk hasn't published yet." />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[620px] text-sm">
            <thead>
              <tr className="border-y border-line text-left text-2xs text-dim">
                <th className="px-4 py-2 font-medium sm:px-5">Strategy</th>
                <th className="px-2 py-2 text-right font-medium">Today</th>
                <th className="px-2 py-2 text-right font-medium">Net</th>
                <th className="px-2 py-2 text-right font-medium">Trades</th>
                <th className="px-2 py-2 text-right font-medium">Win %</th>
                <th className="px-2 py-2 text-right font-medium">Profit factor</th>
                <th className="px-2 py-2 pr-4 text-right font-medium sm:pr-5">Your account</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {rows.map((r) => (
                <tr key={r.id}>
                  <td className="px-4 py-2 sm:px-5">{r.name}</td>
                  <td className={clsx("num px-2 text-right", tcls(r.today))}>{rs(r.today)}</td>
                  <td className={clsx("num px-2 text-right font-medium", tcls(r.all?.net))}>{rs(r.all?.net)}</td>
                  <td className="num px-2 text-right">{r.all?.trades ?? 0}</td>
                  <td className="num px-2 text-right">{r.all?.win_rate != null ? `${r.all.win_rate}%` : "—"}</td>
                  <td className="num px-2 text-right">{r.all?.profit_factor ?? "—"}</td>
                  <td className={clsx("num px-2 pr-4 text-right sm:pr-5", tcls(r.net))}>
                    {rs(r.net)} <span className="text-2xs text-dim">({r.trades})</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!any ? <p className="px-4 py-3 text-xs text-dim sm:px-5">No live trades yet — the first ones appear on the next trading day after 9:30.</p> : null}
        </div>
      )}
    </Panel>
  );
}

/* ── Net P&L bars ────────────────────────────────────────────────────────── */

const pick = (r: LabRow, b: Basis) => (b === "all" ? r.stats : r.stats_fit);

function NetBars({ rows, basis }: { rows: LabRow[]; basis: Basis }) {
  const data = [...rows].sort((a, b) => (pick(b, basis).net ?? 0) - (pick(a, basis).net ?? 0));
  const max = Math.max(1, ...data.map((r) => Math.abs(pick(r, basis).net ?? 0)));
  return (
    <Panel>
      <PanelHead title="Net P&L by strategy" sub={basis === "all" ? "every signal, 1 lot, after costs" : "only trades your account could take"} />
      <div className="space-y-2 px-4 pb-5 sm:px-5" role="list">
        {data.map((r) => {
          const s = pick(r, basis);
          const v = s.net ?? 0;
          const w = (Math.abs(v) / max) * 50;
          return (
            <div
              key={r.id}
              role="listitem"
              className="group grid grid-cols-[minmax(0,150px)_minmax(0,1fr)_72px] items-center gap-2"
              title={`${r.name}: ${rs(v)} · ${s.trades ?? 0} trades · win ${s.win_rate ?? 0}% · PF ${s.profit_factor ?? "—"} · max DD ${rs(s.max_drawdown)}`}
            >
              <span className="truncate text-xs text-ink-2">{r.name}</span>
              <div className="relative h-4">
                <div className="absolute top-0 left-1/2 h-full w-px bg-line-strong" />
                <div
                  className={clsx("absolute top-0.5 h-3 transition-opacity group-hover:opacity-80", v >= 0 ? "rounded-r-[4px] bg-up" : "rounded-l-[4px] bg-down")}
                  style={v >= 0 ? { left: "50%", width: `${w}%` } : { right: "50%", width: `${w}%` }}
                />
              </div>
              <span className={clsx("num text-right text-xs", tcls(v))}>{rs(v)}</span>
            </div>
          );
        })}
      </div>
    </Panel>
  );
}

/* ── Regime ──────────────────────────────────────────────────────────────── */

function Regime({ lab }: { lab: LabReport }) {
  const days = lab.session_dates ?? Object.keys(lab.regimes ?? {}).sort();
  const now = lab.market_now;
  const color = (k?: string, dir?: string) =>
    k === "trend" ? (dir === "up" ? "bg-up" : "bg-down") : k === "range" ? "bg-info/50" : k === "mixed" ? "bg-line-strong" : "bg-line";
  return (
    <Panel>
      <PanelHead title="What kind of market it has been" sub="Each session classified from its own candles" />
      <div className="px-4 sm:px-5">
        {(["NIFTY", "BANKNIFTY"] as const).map((k) => (
          <div key={k} className="mb-3">
            <div className="mb-1 text-2xs text-dim">{k === "NIFTY" ? "NIFTY 50" : "BANK NIFTY"}</div>
            <div className="flex gap-[2px]">
              {days.map((d) => {
                const r = lab.regimes[d]?.[k];
                return (
                  <div
                    key={d}
                    className={clsx("h-6 flex-1 rounded-[2px]", color(r?.kind, r?.dir))}
                    title={`${d}: ${r?.kind ?? "—"}${r?.kind === "trend" ? ` ${r.dir}` : ""} · ${r?.change_pct != null ? `${r.change_pct > 0 ? "+" : ""}${r.change_pct}%` : ""}`}
                  />
                );
              })}
            </div>
          </div>
        ))}
        <div className="flex flex-wrap gap-3 text-2xs text-dim">
          <Key c="bg-up">trend day up</Key>
          <Key c="bg-down">trend day down</Key>
          <Key c="bg-info/50">range day</Key>
          <Key c="bg-line-strong">mixed</Key>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-3 px-4 pt-4 pb-4 sm:px-5">
        <Stat k="Last 10 sessions" v={`${now.trend_share}% trend · ${now.range_share}% range`} sub={`mostly ${now.dominant} days`} />
        <Stat
          k="4H trend now"
          v={now.trend_4h?.NIFTY?.label ?? "—"}
          sub={`NIFTY · BANK NIFTY ${now.trend_4h?.BANKNIFTY?.label ?? "—"}`}
        />
      </div>
      <Explain>
        <p>
          A <b>trend day</b> closes far from where it opened with a wide range (body ≥ 55% of the range and range ≥ 0.8× the daily ATR). A <b>range day</b> ends near
          where it started or barely moves. Breakout and momentum strategies make their money on trend days and bleed on range days; option selling is the opposite —
          which is why the &quot;right&quot; strategy depends on which kind of market you are in.
        </p>
      </Explain>
    </Panel>
  );
}

function Key({ c, children }: { c: string; children: React.ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className={clsx("inline-block size-2.5 rounded-[2px]", c)} />
      {children}
    </span>
  );
}

/* ── Full table ──────────────────────────────────────────────────────────── */

function LabTable({ rows, basis }: { rows: LabRow[]; basis: Basis }) {
  const [sort, setSort] = useState<"net" | "pf" | "dd" | "win" | "recent">("net");
  const data = useMemo(() => {
    const key = (r: LabRow) => {
      const s = pick(r, basis);
      return sort === "net" ? s.net ?? 0 : sort === "pf" ? s.profit_factor ?? 0 : sort === "dd" ? s.max_drawdown ?? -1e12 : sort === "win" ? s.win_rate ?? 0 : r.recent.net;
    };
    return [...rows].sort((a, b) => key(b) - key(a));
  }, [rows, basis, sort]);
  return (
    <Panel>
      <PanelHead
        title="Side by side"
        sub="Sort by what matters to you — profit, consistency, or the smallest pain"
        right={
          <Segmented
            size="xs"
            value={sort}
            onChange={setSort}
            options={[
              { value: "net", label: "Profit" },
              { value: "pf", label: "Profit factor" },
              { value: "dd", label: "Smallest drawdown" },
              { value: "win", label: "Win rate" },
              { value: "recent", label: "Last 10 days" },
            ]}
          />
        }
      />
      <div className="overflow-x-auto">
        <table className="w-full min-w-[900px] text-xs">
          <thead>
            <tr className="border-y border-line text-left text-2xs text-dim">
              <th className="px-4 py-2 font-medium sm:px-5">Strategy</th>
              <th className="px-2 py-2 text-right font-medium">Trades</th>
              <th className="px-2 py-2 text-right font-medium">Win %</th>
              <th className="px-2 py-2 text-right font-medium">Net</th>
              <th className="px-2 py-2 text-right font-medium">Profit factor</th>
              <th className="px-2 py-2 text-right font-medium">Avg win / loss</th>
              <th className="px-2 py-2 text-right font-medium">Max drawdown</th>
              <th className="px-2 py-2 text-right font-medium">Trend days</th>
              <th className="px-2 py-2 text-right font-medium">Range days</th>
              <th className="px-2 py-2 text-right font-medium">Last 10</th>
              <th className="px-2 py-2 pr-4 text-right font-medium sm:pr-5">Fits ₹ acct</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {data.map((r) => {
              const s = pick(r, basis);
              return (
                <tr key={r.id}>
                  <td className="px-4 py-2.5 sm:px-5">
                    <div className="font-medium">{r.name}</div>
                    <div className="text-2xs text-dim">best in {r.best_in}</div>
                  </td>
                  <td className="num px-2 text-right">{s.trades ?? 0}</td>
                  <td className="num px-2 text-right">{s.win_rate != null ? `${s.win_rate}%` : "—"}</td>
                  <td className={clsx("num px-2 text-right font-medium", tcls(s.net))}>{rs(s.net)}</td>
                  <td className="num px-2 text-right">{s.profit_factor ?? "—"}</td>
                  <td className="num px-2 text-right">
                    {rs(s.avg_win)} / {rs(s.avg_loss)}
                  </td>
                  <td className="num px-2 text-right text-down">{s.max_drawdown ? rs(s.max_drawdown) : "—"}</td>
                  <td className={clsx("num px-2 text-right", tcls(r.by_regime.trend.net))}>{rs(r.by_regime.trend.net)}</td>
                  <td className={clsx("num px-2 text-right", tcls(r.by_regime.range.net))}>{rs(r.by_regime.range.net)}</td>
                  <td className={clsx("num px-2 text-right", tcls(r.recent.net))}>{rs(r.recent.net)}</td>
                  <td className="num px-2 pr-4 text-right sm:pr-5">{r.affordable ? `${r.fit_share ?? 0}%` : "margin"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <Explain>
        <p>
          <b>Trend days / Range days</b> split the 1-lot P&amp;L by the kind of session it was earned in — the best clue to which strategy suits the market you are
          in now. <b>Fits ₹ acct</b> is the share of the strategy&apos;s signals an account of your size could actually take; a great
          strategy you can only take 10% of the time is not a strategy you can run yet.
        </p>
      </Explain>
    </Panel>
  );
}

/* ── Small-multiple equity curves ────────────────────────────────────────── */

function Mini({ pts, base }: { pts: number[]; base: number }) {
  const W = 220,
    H = 56,
    P = 3;
  if (pts.length < 2) return null;
  const lo = Math.min(base, ...pts),
    hi = Math.max(base, ...pts),
    sp = hi - lo || 1;
  const x = (i: number) => P + (i / (pts.length - 1)) * (W - 2 * P);
  const y = (v: number) => H - P - ((v - lo) / sp) * (H - 2 * P);
  const d = pts.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  const up = pts.at(-1)! >= base;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-14 w-full" preserveAspectRatio="none" aria-hidden>
      <line x1={P} x2={W - P} y1={y(base)} y2={y(base)} stroke="var(--color-line-strong)" strokeDasharray="2 3" vectorEffect="non-scaling-stroke" />
      <path d={d} fill="none" stroke={up ? "var(--color-up)" : "var(--color-down)"} strokeWidth="2" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
    </svg>
  );
}

function Curves({ lab }: { lab: LabReport }) {
  const rows = [...lab.strategies].sort((a, b) => (b.stats.net ?? 0) - (a.stats.net ?? 0));
  return (
    <Panel>
      <PanelHead title="Equity curves" sub={`1 lot per signal, starting ₹${num(lab.capital, 0)} — same scale within each card, dashed line = start`} />
      <div className="grid grid-cols-1 gap-3 px-4 pb-5 sm:grid-cols-2 sm:px-5 lg:grid-cols-3">
        {rows.map((r) => (
          <div key={r.id} className="rounded-2xl border border-line bg-card-2 p-3" title={`${r.name}: ${rs(r.stats.net)} · max drawdown ${rs(r.stats.max_drawdown)}`}>
            <div className="flex items-baseline justify-between gap-2">
              <span className="truncate text-xs font-medium">{r.name}</span>
              <span className={clsx("num text-xs", tcls(r.stats.net))}>{rs(r.stats.net)}</span>
            </div>
            <Mini pts={r.curve} base={lab.capital} />
            <div className="flex justify-between text-2xs text-dim">
              <span>{r.stats.trades ?? 0} trades</span>
              <span>max DD {rs(r.stats.max_drawdown)}</span>
            </div>
          </div>
        ))}
      </div>
    </Panel>
  );
}

/* ── Strategy cards ──────────────────────────────────────────────────────── */

function StrategyCards({ rows }: { rows: LabRow[] }) {
  return (
    <Panel>
      <PanelHead title="The nine strategies" sub="Rules, how trades ended, and why signals were passed on" />
      <div className="grid grid-cols-1 gap-3 px-4 pb-5 sm:px-5 lg:grid-cols-2">
        {rows.map((r) => {
          const ex = Object.entries(r.exits ?? {}).sort((a, b) => b[1] - a[1]);
          return (
            <details key={r.id} className="group rounded-2xl border border-line bg-card-2 p-3.5">
              <summary className="flex cursor-pointer list-none items-start justify-between gap-2">
                <div>
                  <div className="text-sm font-semibold">{r.name}</div>
                  <div className="text-2xs text-dim">best in {r.best_in}</div>
                </div>
                <div className="flex items-center gap-2">
                  {r.style === "sell" ? <Chip tone="info">selling</Chip> : <Chip>buying</Chip>}
                  <span className="text-dim transition-transform group-open:rotate-90">›</span>
                </div>
              </summary>
              <p className="mt-2 text-xs text-ink-2">{r.summary}</p>
              <ol className="mt-2 space-y-1 text-xs text-ink-2">
                {r.rules.map((x, i) => (
                  <li key={i}>
                    {i + 1}. {x}
                  </li>
                ))}
              </ol>
              {ex.length ? (
                <p className="mt-2 text-2xs text-dim">How trades ended: {ex.map(([k, v]) => `${k} ${v}`).join(" · ")}</p>
              ) : null}
              {r.skips?.length ? (
                <div className="mt-1 text-2xs text-dim">
                  Most common skip: {r.skips[0].reason.replace(/N/g, "#")} ({r.skips[0].count}×)
                </div>
              ) : null}
              {r.sample?.length ? (
                <ul className="mt-2 space-y-0.5 text-2xs text-dim">
                  {r.sample.slice(-3).map((t) => (
                    <li key={t.id}>
                      {t.date.slice(5)} {t.option} · <span className={tcls(t.net)}>{rs(t.net)}</span> · {t.exit}
                    </li>
                  ))}
                </ul>
              ) : null}
            </details>
          );
        })}
      </div>
    </Panel>
  );
}

