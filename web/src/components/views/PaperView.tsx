"use client";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { useDesk, usePaperTrades } from "@/lib/client";
import type { LeaderRow, PaperBook, PaperDesk, PaperTrade } from "@/lib/desk-types";
import { num, timeIST } from "@/lib/format";
import { DeskStamp, NoDesk, Stat } from "../desk/panels";
import { Chip, Empty, Explain, PageHeader, Panel, PanelHead, Segmented, Tag, clsx } from "../ui";

const rs = (x: number | null | undefined, sign = true) =>
  x == null ? "—" : `${sign && x > 0 ? "+" : x < 0 ? "−" : ""}₹${num(Math.abs(x), 0)}`;
const f0 = (x: number | null | undefined) => num(x, 0);
const toneOf = (x: number | null | undefined) => (x == null || Math.abs(x) < 1 ? undefined : x > 0 ? "up" : "down") as "up" | "down" | undefined;

export function PaperView() {
  const { desk, loaded, error } = useDesk();
  const { trades: dbTrades } = usePaperTrades();
  const paper = desk?.paper as PaperDesk | undefined;
  const [sel, setSel] = useState<string | null>(null);
  useEffect(() => {
    if (!sel && paper?.primary) setSel(paper.primary);
  }, [paper?.primary, sel]);
  const book: PaperBook | undefined = paper?.books?.[sel ?? paper?.primary ?? ""] ?? paper;
  const meta = paper?.catalog?.find((c) => c.id === (sel ?? paper?.primary));
  return (
    <>
      <PageHeader
        kicker="Paper trading · live market, play money"
        title="Strategy desk"
        right={
          <div className="flex flex-wrap items-center gap-2">
            {desk ? <DeskStamp desk={desk} /> : null}
            <Link href="/report" className="press rounded-full border border-accent-line bg-accent-muted px-3 py-1 text-xs font-medium text-accent">
              Full report →
            </Link>
            <Link href="/settings" className="press rounded-full border border-line px-3 py-1 text-xs text-ink-2 hover:border-line-strong">
              Settings
            </Link>
          </div>
        }
      >
        {paper?.catalog?.length ?? 9} strategies trade the live NIFTY / BANK NIFTY option market side by side, every day, with the same money rules. No broker, no real
        orders — fills come from NSE&apos;s live option prices.
      </PageHeader>
      {!desk || !paper ? (
        <NoDesk loaded={loaded} error={error} />
      ) : (
        <div className="flex flex-col gap-4 lg:gap-5">
          <Leaderboard rows={paper.leaderboard ?? []} primary={paper.primary} selected={sel} onSelect={setSel} capital={paper.settings?.capital} />
          {book ? (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-xl font-semibold tracking-tight">{meta?.name ?? book.strategy}</h2>
                {sel === paper.primary ? <Chip tone="accent">your primary · Telegram alerts</Chip> : null}
                {meta?.style === "sell" ? <Chip tone="info">option selling</Chip> : <Chip>option buying</Chip>}
              </div>
              <BookTop book={book} />
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)] lg:gap-5">
                <div className="flex flex-col gap-4 lg:gap-5">
                  <OpenPosition book={book} desk={desk} />
                  <TodayTrades book={book} />
                </div>
                <div className="flex flex-col gap-4 lg:gap-5">
                  <StrategyRules meta={meta} />
                  <Skipped book={book} />
                </div>
              </div>
              <Performance book={book} />
              <Journal trades={mergeTrades(dbTrades, desk.paper, sel ?? paper.primary)} />
            </>
          ) : null}
        </div>
      )}
    </>
  );
}

function mergeTrades(db: PaperTrade[], paper: PaperDesk, sid: string): PaperTrade[] {
  const m = new Map<string, PaperTrade>();
  db.forEach((t) => m.set(t.id, t));
  Object.values(paper.books ?? {}).forEach((b) => b.trades?.forEach((t) => m.set(t.id, t)));
  // Newest first by ENTRY TIME. Sorting by id put NIFTY above BANKNIFTY within a day regardless of
  // when they traded ("…-NIFTY-1" > "…-BANKNIFTY-2"), and "-10" before "-2".
  const at = (t: PaperTrade) => String(t.entry?.t ?? t.date ?? "");
  return [...m.values()]
    .filter((t) => (t.strategy ?? "trend_pullback") === sid)
    .sort((a, b) => (at(a) === at(b) ? (a.id < b.id ? 1 : -1) : at(a) < at(b) ? 1 : -1));
}

/* ── Leaderboard ─────────────────────────────────────────────────────────── */

function Leaderboard({ rows, primary, selected, onSelect, capital }: { rows: LeaderRow[]; primary: string; selected: string | null; onSelect: (id: string) => void; capital?: number }) {
  const [view, setView] = useState<"all" | "account">("all");
  return (
    <Panel>
      <PanelHead
        title="Live leaderboard"
        sub={view === "all" ? "Every signal, 1 lot — does the strategy itself work?" : `Only trades a ₹${f0(capital)} account could take under your risk rules`}
        right={
          <Segmented
            size="xs"
            value={view}
            onChange={setView}
            options={[
              { value: "all", label: "Strategy (1 lot)" },
              { value: "account", label: "Your account" },
            ]}
          />
        }
      />
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-sm">
          <thead>
            <tr className="border-y border-line text-left text-2xs text-dim">
              <th className="px-4 py-2 font-medium sm:px-5">Strategy</th>
              <th className="px-2 py-2 text-right font-medium">Today</th>
              <th className="px-2 py-2 text-right font-medium">Net P&amp;L</th>
              <th className="px-2 py-2 text-right font-medium">Trades</th>
              <th className="px-2 py-2 text-right font-medium">Win %</th>
              <th className="px-2 py-2 text-right font-medium">Profit factor</th>
              <th className="px-2 py-2 text-right font-medium">Avg loss</th>
              <th className="px-2 py-2 pr-4 text-right font-medium sm:pr-5">Max drawdown</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {rows.map((r, i) => {
              const s = view === "all" ? r.all : { trades: r.trades, net: r.net, win_rate: r.win_rate, profit_factor: r.profit_factor, avg_loss: r.avg_loss, max_drawdown: r.max_drawdown };
              return (
                <tr
                  key={r.id}
                  onClick={() => onSelect(r.id)}
                  className={clsx("cursor-pointer transition-colors hover:bg-hover", selected === r.id && "bg-accent-muted/60")}
                >
                  <td className="px-4 py-2.5 sm:px-5">
                    <div className="flex items-center gap-2">
                      <span className="num w-4 text-2xs text-dim">{i + 1}</span>
                      <span className="font-medium">{r.name}</span>
                      {r.id === primary ? <span className="text-2xs text-accent">★</span> : null}
                      {!r.affordable ? <span className="text-2xs text-dim">benchmark</span> : null}
                    </div>
                    <div className="pl-6 text-2xs text-dim">
                      {r.open ? (
                        <span className="text-accent">
                          in trade: {r.open.name} {rs(r.open.pnl)}
                        </span>
                      ) : (
                        <>best in {r.best_in}</>
                      )}
                    </div>
                  </td>
                  <td className={clsx("num px-2 text-right", toneOf(r.today) === "up" ? "text-up" : toneOf(r.today) === "down" ? "text-down" : "text-dim")}>{rs(r.today)}</td>
                  <td className={clsx("num px-2 text-right font-medium", toneOf(s.net) === "up" ? "text-up" : toneOf(s.net) === "down" ? "text-down" : "")}>{rs(s.net)}</td>
                  <td className="num px-2 text-right">{s.trades ?? 0}</td>
                  <td className="num px-2 text-right">{s.win_rate != null ? `${s.win_rate}%` : "—"}</td>
                  <td className="num px-2 text-right">{s.profit_factor ?? "—"}</td>
                  <td className="num px-2 text-right text-down">{s.avg_loss != null ? rs(s.avg_loss) : "—"}</td>
                  <td className="num px-2 pr-4 text-right text-down sm:pr-5">{s.max_drawdown ? rs(s.max_drawdown) : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <Explain>
        <p>
          <b>Strategy (1 lot)</b> takes every signal with one lot, whatever it costs — the honest test of whether the strategy&apos;s rules make money in this market.{" "}
          <b>Your account</b> counts only trades whose option cost and risk fit your capital and risk-per-trade setting — what you could actually have done.
        </p>
        <p>
          <b>Profit factor</b> = total won ÷ total lost (above 1 = profitable; 1.5+ is good). <b>Max drawdown</b> = the worst peak-to-trough fall in P&amp;L — how much
          pain you&apos;d have sat through. A strategy with a smaller profit but a much smaller drawdown is often the better one to trade.
        </p>
        <p>Click a row to see that strategy&apos;s book below.</p>
      </Explain>
    </Panel>
  );
}

/* ── Book header ─────────────────────────────────────────────────────────── */

function BookTop({ book }: { book: PaperBook }) {
  const d = book.day;
  const v = d?.verdict;
  const st = book.stats;
  const cap = book.settings?.capital ?? 0;
  const statusTone = d?.status === "in trade" ? "accent" : d?.status === "stopped" ? "down" : d?.status === "closed" ? "neutral" : "info";
  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat k="Your account equity" v={`₹${f0(book.equity)}`} sub={`started ₹${f0(cap)} · ${rs(book.equity - cap)}`} tone={toneOf(book.equity - cap)} />
        <Stat k="Today" v={rs(d?.realised_fit ?? d?.realised)} sub={`${book.trades?.length ?? 0} of ${book.settings?.max_trades_per_day ?? 2} trades`} tone={toneOf(d?.realised_fit ?? d?.realised)} />
        <Stat k="All-time (account)" v={rs(st?.net ?? 0)} sub={`${st?.trades ?? 0} trades · ${st?.win_rate ?? 0}% win`} tone={toneOf(st?.net)} />
        <Stat k="All signals (1 lot)" v={rs(book.stats_all?.net ?? 0)} sub={`${book.stats_all?.trades ?? 0} trades · ${book.stats_all?.win_rate ?? 0}% win`} tone={toneOf(book.stats_all?.net)} />
      </div>
      <div
        className={clsx(
          "rounded-2xl border p-4",
          v?.tone === "up" ? "border-[#9cc29a40] bg-up-muted/40" : v?.tone === "down" ? "border-[#e58c7a40] bg-down-muted/40" : "border-line bg-card",
        )}
      >
        <div className="flex flex-wrap items-center gap-2">
          <Chip tone={statusTone as "accent" | "down" | "neutral" | "info"}>{d?.status ?? "—"}</Chip>
          <span className="text-xs text-dim">{book.date}</span>
        </div>
        <p className="mt-2 text-sm text-ink">{v?.text ?? "Waiting for the session."}</p>
        {d?.reason ? <p className="mt-1 text-xs text-down">{d.reason}</p> : null}
        {!d?.reason && book.entry_block && d?.status !== "closed" ? <p className="mt-1 text-xs text-dim">New entries paused: {book.entry_block}</p> : null}
      </div>
    </div>
  );
}

/* ── Open position ───────────────────────────────────────────────────────── */

function OpenPosition({ book, desk }: { book: PaperBook; desk: NonNullable<ReturnType<typeof useDesk>["desk"]> }) {
  const tr = book.trades?.find((t) => t.status === "open");
  if (!tr) {
    return (
      <Panel>
        <PanelHead title="No open position" sub="What the desk is waiting for" />
        <div className="space-y-3 px-4 pb-5 sm:px-5">
          {(["NIFTY", "BANKNIFTY"] as const).map((k) => {
            const ix = desk.indices?.[k];
            if (!ix?.watch?.length) return null;
            return (
              <div key={k}>
                <div className="mb-1 text-xs font-medium">{ix.label}</div>
                <ul className="space-y-1 text-xs text-ink-2">
                  {ix.watch.map((w, i) => (
                    <li key={i}>• {w}</li>
                  ))}
                </ul>
              </div>
            );
          })}
          <p className="text-2xs text-dim">(The checklist above is for the Desk strategy; every other strategy follows its own rules — see the right panel.)</p>
        </div>
      </Panel>
    );
  }
  return (
    <Panel>
      <PanelHead title="Open position" right={<Chip tone="accent">live</Chip>} />
      <TradeCard tr={tr} open />
    </Panel>
  );
}

function Ladder({ tr }: { tr: PaperTrade }) {
  if (tr.stop.spot == null || tr.target.spot == null) return null;
  const up = tr.side === "bull";
  const lo = up ? tr.stop.spot : tr.target.spot;
  const hi = up ? tr.target.spot : tr.stop.spot;
  const at = (x: number) => Math.max(0, Math.min(100, ((x - lo) / (hi - lo || 1)) * 100));
  const now = tr.mark?.spot ?? tr.entry.spot;
  return (
    <div className="px-4 py-3 sm:px-5">
      <div className="relative h-2 rounded-full bg-gradient-to-r from-down/50 via-line to-up/50" style={up ? undefined : { transform: "scaleX(-1)" }}>
        <span className="absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-ink bg-bg" style={{ left: `${at(tr.entry.spot)}%` }} />
        <span className="live-dot absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full bg-accent" style={{ left: `${at(now)}%` }} />
      </div>
      <div className="mt-1.5 flex justify-between text-2xs">
        <span className="text-down">SL {f0(tr.stop.spot)}</span>
        <span className="text-dim">entry {f0(tr.entry.spot)} · now {f0(now)}</span>
        <span className="text-up">target {f0(tr.target.spot)}</span>
      </div>
    </div>
  );
}

function TradeCard({ tr, open }: { tr: PaperTrade; open?: boolean }) {
  const pnl = open ? tr.mark?.pnl : tr.pnl?.net;
  const fit = tr.account_fit;
  return (
    <div>
      <div className="flex flex-wrap items-start justify-between gap-2 px-4 sm:px-5">
        <div>
          <div className="text-base font-semibold">{tr.option.name}</div>
          <div className="text-xs text-dim">
            {tr.setup} · {tr.option.qty} qty · {tr.option.label}
            {tr.option.delta ? ` · Δ ${tr.option.delta}` : ""} · {tr.trend_4h ?? ""}
          </div>
          {fit && !fit.ok ? <div className="mt-1 text-2xs text-accent">1-lot record only — {fit.why}</div> : null}
        </div>
        <div className="text-right">
          <div className={clsx("num text-xl font-semibold", (pnl ?? 0) > 0 ? "text-up" : (pnl ?? 0) < 0 ? "text-down" : "")}>{rs(pnl)}</div>
          <div className="text-2xs text-dim">{open ? `marked ₹${num(tr.mark?.premium)} (${tr.mark?.src})` : tr.pnl ? `${tr.pnl.r > 0 ? "+" : ""}${tr.pnl.r}R · charges ₹${f0(tr.pnl.charges)}` : ""}</div>
        </div>
      </div>
      <div className="grid grid-cols-3 gap-2 px-4 pt-3 text-xs sm:px-5">
        <Mini k="Entry" v={`₹${num(tr.entry.premium)}`} s={`${timeIST(tr.entry.t)} · ${tr.legs ? "credit" : `spot ${f0(tr.entry.spot)}`}`} />
        <Mini k={tr.legs ? "Stop (per leg)" : "Stop"} v={tr.legs ? "+25%" : `₹${num(tr.stop.premium)}`} s={tr.stop.spot != null ? `spot ${f0(tr.stop.spot)} · ${tr.trail}` : "premium-based"} />
        <Mini k="Target" v={tr.legs ? "keep credit" : `₹${num(tr.target.premium)}`} s={tr.target.spot != null ? `spot ${f0(tr.target.spot)}${tr.rr ? ` · 1:${tr.rr}` : ""}` : tr.target.note} />
      </div>
      {tr.legs ? (
        <div className="flex flex-wrap gap-2 px-4 pt-2 text-2xs text-dim sm:px-5">
          {tr.legs.map((l) => (
            <span key={l.kind} className="rounded-full border border-line px-2 py-0.5">
              {l.kind} sold ₹{num(l.entry)} · {l.status === "open" ? `now ₹${num(l.mark)}` : `${l.status} @ ₹${num(l.exit)}`}
            </span>
          ))}
        </div>
      ) : (
        <Ladder tr={tr} />
      )}
      {tr.exit ? <p className="px-4 pt-2 text-xs text-ink-2 sm:px-5">Exit {timeIST(tr.exit.t)}: {tr.exit.reason}</p> : null}
      {tr.grade ? (
        <p className="px-4 pt-1 text-xs text-dim sm:px-5">
          <b className="text-ink-2">Grade {tr.grade.grade}:</b> {tr.grade.lesson}
        </p>
      ) : null}
      <details className="mx-4 mt-2 mb-4 text-xs sm:mx-5">
        <summary className="cursor-pointer text-dim hover:text-ink-2">Why this trade · timeline</summary>
        <ul className="mt-2 space-y-1 text-ink-2">
          {tr.why.map((w, i) => (
            <li key={i}>• {w}</li>
          ))}
        </ul>
        <ul className="mt-2 space-y-1 border-l border-line pl-3 text-dim">
          {tr.events.map((e, i) => (
            <li key={i}>
              <span className="num text-ink-2">{timeIST(e.t)}</span> {e.text}
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}

function Mini({ k, v, s }: { k: string; v: string; s?: string }) {
  return (
    <div className="rounded-xl border border-line bg-card-2 p-2">
      <div className="text-2xs text-dim">{k}</div>
      <div className="num font-medium">{v}</div>
      {s ? <div className="num truncate text-2xs text-dim">{s}</div> : null}
    </div>
  );
}

function TodayTrades({ book }: { book: PaperBook }) {
  const closed = (book.trades ?? []).filter((t) => t.status === "closed");
  return (
    <Panel>
      <PanelHead title="Today's closed trades" />
      {closed.length ? (
        <div className="divide-y divide-line border-t border-line pt-3">
          {closed.map((t) => (
            <div key={t.id} className="pt-3 first:pt-0">
              <TradeCard tr={t} />
            </div>
          ))}
        </div>
      ) : (
        <Empty title="No closed trades yet today." />
      )}
    </Panel>
  );
}

function StrategyRules({ meta }: { meta?: { name: string; summary: string; rules: string[]; best_in: string; style: string } }) {
  if (!meta) return null;
  return (
    <Panel>
      <PanelHead title="The rules" sub={`Designed for ${meta.best_in}`} right={<Tag kind="engine">strategies.py</Tag>} />
      <p className="px-4 text-sm text-ink-2 sm:px-5">{meta.summary}</p>
      <ol className="space-y-1.5 px-4 pt-3 pb-4 text-xs text-ink-2 sm:px-5">
        {meta.rules.map((r, i) => (
          <li key={i} className="flex gap-2">
            <span className="num text-dim">{i + 1}.</span>
            {r}
          </li>
        ))}
      </ol>
      <Explain title="Money rules shared by every strategy">
        <p>
          One lot per trade, one trade at a time, at most your daily trade limit, entries 9:30–2:30, everything closed by 3:15. Option buying picks the 1-in-the-money
          strike if it fits your risk, else at-the-money, else 1 out-of-the-money. Buys fill at the live ask, sells at the bid; stops fill like a resting stop order
          with 1% slippage; charges include brokerage, STT (0.15%), exchange fees, GST and stamp duty.
        </p>
      </Explain>
    </Panel>
  );
}

function Skipped({ book }: { book: PaperBook }) {
  const sk = [...(book.skips ?? [])].reverse().slice(0, 12);
  return (
    <Panel>
      <PanelHead title="Signals it passed on" sub="Every skip is a reason, not a guess" />
      {sk.length ? (
        <ul className="divide-y divide-line border-t border-line">
          {sk.map((s, i) => (
            <li key={i} className="px-4 py-2 text-xs sm:px-5">
              <span className="num text-dim">{timeIST(s.t)}</span> · {s.key} · {s.setup} ({s.side})<div className="text-ink-2">{s.reason}</div>
            </li>
          ))}
        </ul>
      ) : (
        <Empty title="Nothing skipped today." />
      )}
    </Panel>
  );
}

/* ── Performance ─────────────────────────────────────────────────────────── */

function Curve({ pts, base }: { pts: { date: string; equity: number }[]; base: number }) {
  if (pts.length < 2) return <p className="px-4 pb-4 text-xs text-dim sm:px-5">The equity curve appears after two trading days.</p>;
  const W = 640,
    H = 160,
    P = 6;
  const ys = [base, ...pts.map((p) => p.equity)];
  const lo = Math.min(...ys),
    hi = Math.max(...ys),
    span = hi - lo || 1;
  const x = (i: number) => P + (i / (pts.length - 1)) * (W - 2 * P);
  const y = (v: number) => H - P - ((v - lo) / span) * (H - 2 * P);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.equity).toFixed(1)}`).join("");
  const up = pts.at(-1)!.equity >= base;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-40 w-full" preserveAspectRatio="none" role="img" aria-label="equity curve">
      <line x1={P} x2={W - P} y1={y(base)} y2={y(base)} stroke="var(--color-line-strong)" strokeDasharray="3 4" vectorEffect="non-scaling-stroke" />
      <path d={d} fill="none" stroke={up ? "var(--color-up)" : "var(--color-down)"} strokeWidth="1.6" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function Performance({ book }: { book: PaperBook }) {
  const [view, setView] = useState<"account" | "all">("account");
  const st = view === "account" ? book.stats : book.stats_all ?? book.stats;
  const cap = book.settings?.capital ?? 0;
  return (
    <Panel>
      <PanelHead
        title="Performance"
        sub={book.settings?.start_date ? `since ${book.settings.start_date}` : "all time"}
        right={<Segmented size="xs" value={view} onChange={setView} options={[{ value: "account", label: "Your account" }, { value: "all", label: "All signals" }]} />}
      />
      {!st?.trades ? (
        <Empty title="No closed trades yet.">Stats fill in as the strategy trades. Judge it after 20+ trades — a handful of trades says little.</Empty>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 px-4 sm:grid-cols-4 sm:px-5">
            <Stat k="Net P&L" v={rs(st.net)} sub={`${st.return_pct ?? 0}% on ₹${f0(cap)}`} tone={toneOf(st.net)} />
            <Stat k="Win rate" v={`${st.win_rate ?? 0}%`} sub={`${st.wins} won · ${st.losses} lost`} />
            <Stat k="Avg win / avg loss" v={`${rs(st.avg_win)} / ${rs(st.avg_loss)}`} sub={`profit factor ${st.profit_factor ?? "—"}`} />
            <Stat k="Max drawdown" v={rs(st.max_drawdown)} sub={`${st.max_drawdown_pct ?? 0}% · expectancy ${st.expectancy_r ?? "—"}R`} tone="down" />
          </div>
          <div className="px-2 pt-3 sm:px-3">
            <Curve pts={st.curve ?? []} base={cap} />
          </div>
          <div className="px-4 pb-4 text-2xs text-dim sm:px-5">
            {st.days} trading days · {st.green_days} green · charges paid ₹{f0(st.charges)}
          </div>
        </>
      )}
      <Explain>
        <p>
          <b>Expectancy</b> is the average result per trade in R (R = the amount risked). +0.3R means each trade made 30% of its risk on average — that&apos;s what
          compounds. A 40% win rate is fine if winners are twice the size of losers; a 70% win rate loses money if one loss wipes out five wins.
        </p>
      </Explain>
    </Panel>
  );
}

function Journal({ trades }: { trades: PaperTrade[] }) {
  const closed = useMemo(() => trades.filter((t) => t.status === "closed"), [trades]);
  const [n, setN] = useState(25);
  return (
    <Panel>
      <PanelHead title="Journal" sub={`${closed.length} closed trades`} />
      {closed.length ? (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] text-xs">
            <thead>
              <tr className="border-y border-line text-left text-2xs text-dim">
                <th className="px-4 py-2 font-medium sm:px-5">Date</th>
                <th className="px-2 py-2 font-medium">Option</th>
                <th className="px-2 py-2 font-medium">Setup</th>
                <th className="px-2 py-2 text-right font-medium">Entry → exit</th>
                <th className="px-2 py-2 font-medium">Exit reason</th>
                <th className="px-2 py-2 text-right font-medium">P&amp;L</th>
                <th className="px-2 py-2 pr-4 text-right font-medium sm:pr-5">R · grade</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {closed.slice(0, n).map((t) => (
                <tr key={t.id} className={clsx(t.account_fit && !t.account_fit.ok && "opacity-60")} title={t.account_fit && !t.account_fit.ok ? `1-lot record only: ${t.account_fit.why}` : undefined}>
                  <td className="num px-4 py-2 whitespace-nowrap sm:px-5">
                    {t.date.slice(5)} {timeIST(t.entry.t)}
                  </td>
                  <td className="px-2 whitespace-nowrap">{t.option.name}</td>
                  <td className="px-2 text-ink-2">{t.setup}</td>
                  <td className="num px-2 text-right whitespace-nowrap">
                    ₹{num(t.entry.premium)} → ₹{num(t.exit?.premium)}
                  </td>
                  <td className="max-w-[240px] truncate px-2 text-dim" title={t.exit?.reason}>
                    {t.exit?.reason}
                  </td>
                  <td className={clsx("num px-2 text-right font-medium", (t.pnl?.net ?? 0) > 0 ? "text-up" : "text-down")}>{rs(t.pnl?.net)}</td>
                  <td className="num px-2 pr-4 text-right sm:pr-5">
                    {t.pnl?.r}R · {t.grade?.grade}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {closed.length > n ? (
            <button onClick={() => setN((x) => x + 50)} className="press m-4 rounded-full border border-line px-3 py-1 text-xs text-ink-2">
              Show more
            </button>
          ) : null}
          <p className="px-4 pb-4 text-2xs text-dim sm:px-5">Faded rows are 1-lot-record trades your account couldn&apos;t have taken (hover for why).</p>
        </div>
      ) : (
        <Empty title="No closed trades yet." />
      )}
    </Panel>
  );
}
