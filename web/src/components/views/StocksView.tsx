"use client";
import { useMemo, useState } from "react";
import { Search } from "lucide-react";
import { usePaperSettings, useStocks } from "@/lib/client";
import type { Flow, Idea, Side, StockDetail, StockRadar, TrackSummary, UniverseRow } from "@/lib/stock-types";
import { compact, dateIST, num, pct } from "@/lib/format";
import { Sheet } from "../Sheet";
import { PlaybookTab } from "../market/playbook";
import { Stat } from "../desk/panels";
import { Chip, Empty, Explain, Fresh, PageHeader, Panel, PanelHead, Segmented, Sparkline, Tag, ToneBar, clsx } from "../ui";

type Tab = "month" | "events" | "week" | "news" | "all";

const rs = (x: number | null | undefined) => (x == null ? "—" : `₹${num(x, 0)}`);
const pc = (x: number | null | undefined, d = 1) => pct(x, d);
const tcls = (x: number | null | undefined) => (x == null || Math.abs(x) < 0.05 ? "text-dim" : x > 0 ? "text-up" : "text-down");
const day = (iso: string | null | undefined) => (iso ? new Date(`${iso.slice(0, 10)}T12:00:00+05:30`).toLocaleDateString("en-IN", { day: "2-digit", month: "short" }) : "—");

const FLOW_TONE: Record<string, "up" | "down" | "neutral"> = {
  "long buildup": "up",
  "short covering": "up",
  "short buildup": "down",
  "long unwinding": "down",
};
const FLOW_SHORT: Record<string, string> = {
  "long buildup": "Long buildup",
  "short covering": "Short covering",
  "short buildup": "Short buildup",
  "long unwinding": "Long unwinding",
  "flat OI": "Flat OI",
};

export function StocksView() {
  const { radar, loading, error } = useStocks();
  const [tab, setTab] = useState<Tab>("month");
  const [open, setOpen] = useState<string | null>(null);
  const settings = usePaperSettings();
  const capital = (settings.data?.settings?.capital as number | undefined) ?? null;
  const detail = open && radar ? radar.stocks[open] : null;
  return (
    <>
      <PageHeader
        kicker="Stock options"
        title="F&O stocks to trade"
        right={radar ? <Fresh at={radar.generated_at} label="Scanned" seconds={false} staleAfterMin={8 * 60} /> : null}
      >
        {radar ? (
          <>
            All {radar.market.total} F&amp;O stocks scanned · lists use the {radar.market.eligible} whose options trade enough to get in and out, and skip any in the F&amp;O ban.
          </>
        ) : (
          "Which F&O stocks are moving, which may keep beating or lagging the market this month, and how liquid their options are."
        )}
      </PageHeader>
      {!radar ? (
        <Panel>
          <Empty title={loading ? "Loading…" : error ? `Couldn't load the scan (${error}).` : "The stock scan hasn't run yet."}>
            It refreshes after every pre-market (8:45 AM), midday (11:45 AM) and evening (6 PM) report. To run it now: GitHub → Actions → Market Intelligence Bot → Run
            workflow → run_type = stocks.
          </Empty>
        </Panel>
      ) : (
        <div className="flex flex-col gap-4 lg:gap-5">
          <MarketStrip r={radar} />
          <div className="flex flex-wrap items-center gap-3">
            <Segmented
              value={tab}
              onChange={setTab}
              options={[
                { value: "month", label: "This month" },
                { value: "events", label: "Events ahead" },
                { value: "week", label: "This week" },
                { value: "news", label: "News" },
                { value: "all", label: "Liquidity & flow" },
              ]}
            />
          </div>
          {tab === "month" ? <MonthTab r={radar} onOpen={setOpen} /> : null}
          {tab === "events" ? <PlaybookTab r={radar} onOpen={setOpen} /> : null}
          {tab === "week" ? <WeekTab r={radar} onOpen={setOpen} /> : null}
          {tab === "news" ? <NewsTab r={radar} onOpen={setOpen} /> : null}
          {tab === "all" ? <AllTab r={radar} onOpen={setOpen} /> : null}
        </div>
      )}
      <Sheet open={!!detail} onOpenChange={(o) => !o && setOpen(null)} title={detail ? `${detail.symbol} · ${detail.name}` : "Stock"}>
        {detail && radar ? <StockSheet d={detail} r={radar} capital={capital} /> : null}
      </Sheet>
    </>
  );
}

/* ── Market context ──────────────────────────────────────────────────────── */

function MarketStrip({ r }: { r: StockRadar }) {
  const m = r.market;
  const b = m.buildup ?? {};
  const tot = Object.values(b).reduce((a, x) => a + x, 0) || 1;
  const order = ["long buildup", "short covering", "flat OI", "long unwinding", "short buildup"];
  const color: Record<string, string> = {
    "long buildup": "bg-up",
    "short covering": "bg-up/50",
    "flat OI": "bg-line-strong",
    "long unwinding": "bg-down/50",
    "short buildup": "bg-down",
  };
  return (
    <Panel>
      <div className="grid grid-cols-2 gap-3 px-4 pt-4 pb-3 sm:grid-cols-4 sm:px-5">
        <Stat k="NIFTY this week" v={pc(m.nifty_1w)} tone={m.nifty_1w && m.nifty_1w > 0 ? "up" : "down"} sub={`this month ${pc(m.nifty_1m)}`} />
        <Stat k="F&O stocks up this week" v={`${m.up_1w} of ${m.total}`} sub={`${Math.round((m.up_1w / Math.max(m.total, 1)) * 100)}% breadth`} />
        <Stat k="Strongest sector (week)" v={m.sectors[0]?.sector ?? "—"} sub={m.sectors[0] ? `${pc(m.sectors[0].rs_1w)} vs NIFTY` : undefined} tone="up" />
        <Stat k="Weakest sector (week)" v={m.sectors.at(-1)?.sector ?? "—"} sub={m.sectors.at(-1) ? `${pc(m.sectors.at(-1)!.rs_1w)} vs NIFTY` : undefined} tone="down" />
      </div>
      <div className="px-4 pb-4 sm:px-5">
        <div className="mb-1.5 flex flex-wrap items-baseline justify-between gap-2 text-2xs text-dim">
          <span>
            Futures positioning {r.as_of.live_oi ? "today (live)" : `on ${day(r.as_of.fo)}`} — how traders are positioned across all F&amp;O stocks
          </span>
        </div>
        <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-line">
          {order.map((k) => (b[k] ? <div key={k} className={clsx("h-full", color[k])} style={{ width: `${(b[k] / tot) * 100}%` }} title={`${FLOW_SHORT[k]}: ${b[k]}`} /> : null))}
        </div>
        <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-2xs text-ink-2">
          {order.map((k) =>
            b[k] ? (
              <span key={k} className="inline-flex items-center gap-1">
                <span className={clsx("size-1.5 rounded-full", color[k])} />
                {FLOW_SHORT[k]} {b[k]}
              </span>
            ) : null,
          )}
        </div>
        {m.theme ? <p className="mt-3 text-sm leading-relaxed text-ink-2">{m.theme}</p> : null}
      </div>
    </Panel>
  );
}

/* ── This month (validated model) ───────────────────────────────────────── */

function MonthTab({ r, onOpen }: { r: StockRadar; onOpen: (s: string) => void }) {
  return (
    <>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:gap-5">
        <StockList
          r={r}
          side="up"
          syms={r.lists.month.up}
          title="Likely to beat the market this month"
          sub="Strong 12-month trend + fresh futures longs + put writers below"
          onOpen={onOpen}
          metric={(d) => ({ v: pc(d.tech.ret_1m), sub: "1M", cls: tcls(d.tech.ret_1m) })}
          score={(d) => d.month?.score ?? 0}
          chips={(d) => [flowChip(d.fut.week ?? d.fut.day, "5D"), newsChip(d), eventChip(d), liqChip(d)]}
        />
        <StockList
          r={r}
          side="down"
          syms={r.lists.month.down}
          title="Likely to lag the market this month"
          sub="Weak 12-month trend + fresh futures shorts + call writers above"
          onOpen={onOpen}
          metric={(d) => ({ v: pc(d.tech.ret_1m), sub: "1M", cls: tcls(d.tech.ret_1m) })}
          score={(d) => d.month?.score ?? 0}
          chips={(d) => [flowChip(d.fut.week ?? d.fut.day, "5D"), newsChip(d), eventChip(d), liqChip(d)]}
        />
      </div>
      <TrackPanel t={r.track?.month_model ?? null} note={r.track?.note} at={r.track?.generated_at} kind="month" />
    </>
  );
}

function TrackPanel({ t, note, at, kind }: { t: TrackSummary | null; note?: string; at?: string; kind: "month" | "week" }) {
  if (!t)
    return (
      <Panel>
        <PanelHead title="Track record" />
        <Empty title="No track record yet.">Run GitHub → Actions → Live Desk → leg = lab to build it (it also re-runs every Friday).</Empty>
      </Panel>
    );
  const month = kind === "month";
  return (
    <Panel>
      <PanelHead
        title={month ? "How this list has done" : "Does chasing last week's movers work?"}
        sub={`Walk-forward test · ${t.periods} weekly snapshots, ${dateIST(t.from)} – ${dateIST(t.to)}${at ? ` · updated ${dateIST(at)}` : ""}`}
        right={<Tag kind="engine">stock_backtest.py</Tag>}
      />
      <div className="grid grid-cols-2 gap-3 px-4 pb-3 sm:grid-cols-4 sm:px-5">
        <Stat
          k={month ? "Top 10 vs bottom 10, next month" : "Top gainers vs top losers, next week"}
          v={pc(t.spread_avg, 2)}
          tone={(t.spread_avg ?? 0) > 0 ? "up" : "down"}
          sub={`ahead in ${t.spread_pos_pct ?? "—"}% of periods`}
        />
        <Stat k={month ? "“Higher” picks vs the pack" : "Gainers vs the pack, next week"} v={pc(t.up_excess, 2)} tone={(t.up_excess ?? 0) > 0 ? "up" : "down"} sub={`beat it ${t.up_beat_pct ?? "—"}% of the time`} />
        <Stat k={month ? "“Lower” picks vs the pack" : "Losers vs the pack, next week"} v={pc(t.down_excess, 2)} tone={(t.down_excess ?? 0) < 0 ? "up" : "down"} sub={`lagged it ${t.down_lagged_pct ?? "—"}% of the time`} />
        <div className="rounded-2xl border border-line bg-card-2 p-3">
          <div className="text-2xs text-dim">By period (thirds)</div>
          <div className="mt-1.5 space-y-1">
            {t.by_third.map((b) => (
              <div key={b.from} className="flex items-center justify-between gap-2 text-2xs">
                <span className="text-dim">{day(b.from)}–{day(b.to)}</span>
                <span className={clsx("num font-medium", tcls(b.spread_avg))}>{pc(b.spread_avg, 2)}</span>
              </div>
            ))}
          </div>
        </div>
      </div>
      <Explain title="How to read this">
        {month ? (
          <>
            <p>
              Each week over the last year the same rules picked a top 10 and bottom 10 from the liquid F&amp;O stocks, using only data available that day. The figures show what
              those stocks did over the following month. The edge is real but modest — it has been better at flagging stocks to avoid than at finding winners.
            </p>
            <p>Use the list to choose which stocks to focus on, then time the entry on the chart. It is a tilt, not a trade signal.</p>
          </>
        ) : (
          <p>
            Last week&apos;s biggest gainers were close to a coin flip the following week. The &quot;This week&quot; lists describe what is happening — they are not a forecast.
            Look at <b>how</b> a stock is moving: fresh longs are healthier than short covering, and shorts piling into a rally is a warning.
          </p>
        )}
        {note ? <p className="text-dim">{note}</p> : null}
      </Explain>
    </Panel>
  );
}

/* ── This week (descriptive) ────────────────────────────────────────────── */

const MOVE_TONE = { good: "up", ok: "neutral", warn: "accent", bad: "down" } as const;
const MOVE_SHORT: Record<string, string> = {
  "up|long buildup": "Fresh buying",
  "up|short covering": "Short covering",
  "up|short buildup": "Shorts building ⚠",
  "up|long unwinding": "Longs exiting ⚠",
  "up|flat OI": "No fresh positions",
  "down|short buildup": "Fresh selling",
  "down|long unwinding": "Longs exiting",
  "down|long buildup": "Buyers on the dip ⚠",
  "down|short covering": "Shorts covering ⚠",
  "down|flat OI": "No fresh positions",
};

function WeekTab({ r, onOpen }: { r: StockRadar; onOpen: (s: string) => void }) {
  const moveChip = (d: StockDetail, side: Side) =>
    d.move ? (
      <Chip key="mv" tone={MOVE_TONE[d.move.tone]} title={d.move.text}>
        {MOVE_SHORT[`${side}|${d.move.label}`] ?? d.move.label}
      </Chip>
    ) : null;
  return (
    <>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:gap-5">
        <StockList
          r={r}
          side="up"
          syms={r.lists.week.up}
          title="Biggest gainers this week"
          sub="Last 5 sessions · tagged with how they are rising"
          onOpen={onOpen}
          metric={(d) => ({ v: pc(d.tech.ret_1w), sub: "1W", cls: tcls(d.tech.ret_1w) })}
          chips={(d) => [moveChip(d, "up"), buyersChip(d), eventChip(d), liqChip(d)]}
        />
        <StockList
          r={r}
          side="down"
          syms={r.lists.week.down}
          title="Biggest losers this week"
          sub="Last 5 sessions · tagged with how they are falling"
          onOpen={onOpen}
          metric={(d) => ({ v: pc(d.tech.ret_1w), sub: "1W", cls: tcls(d.tech.ret_1w) })}
          chips={(d) => [moveChip(d, "down"), buyersChip(d), eventChip(d), liqChip(d)]}
        />
      </div>
      <TrackPanel t={r.track?.week_movers ?? null} note={r.track?.note} at={r.track?.generated_at} kind="week" />
    </>
  );
}

/* ── News ────────────────────────────────────────────────────────────────── */

function NewsTab({ r, onOpen }: { r: StockRadar; onOpen: (s: string) => void }) {
  const headline = (d: StockDetail) => d.ai?.catalyst || d.filings[0]?.what || d.news[0]?.title || "";
  return (
    <>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:gap-5">
        {(["up", "down"] as const).map((side) => (
          <Panel key={side}>
            <PanelHead
              title={side === "up" ? "News that could lift" : "News that could hurt"}
              sub={`${r.ai_model ? "AI" : "Keyword (AI unavailable)"} read of the last 7 days of headlines + NSE filings · ${r.news_checked} stocks checked`}
              right={<Tag kind="engine">{r.ai_model ?? "keywords"}</Tag>}
            />
            {!r.lists.news[side].length ? (
              <Empty title="Nothing material this week." />
            ) : (
              <ul className="divide-y divide-line border-t border-line">
                {r.lists.news[side].map((s) => {
                  const d = r.stocks[s];
                  if (!d) return null;
                  return (
                    <li key={s}>
                      <button onClick={() => onOpen(s)} className="press flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-hover/40 sm:px-5">
                        <span className={clsx("mt-1.5 size-2 shrink-0 rounded-full", side === "up" ? "bg-up" : "bg-down")} />
                        <span className="min-w-0 flex-1">
                          <span className="flex items-baseline justify-between gap-2">
                            <span className="font-semibold">{s}</span>
                            <span className={clsx("num text-xs", tcls(d.tech.ret_1w))}>{pc(d.tech.ret_1w)} 1W</span>
                          </span>
                          <span className="mt-0.5 block text-xs leading-snug text-ink-2">{headline(d)}</span>
                          {d.ai?.risk ? <span className="mt-0.5 block text-2xs text-dim">Risk: {d.ai.risk}</span> : null}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </Panel>
        ))}
      </div>
      <Panel>
        <PanelHead title="Results & board meetings ahead" sub="F&O stocks · next 3 weeks" right={<Tag kind="raw">NSE</Tag>} />
        {!r.events.length ? (
          <Empty title="None scheduled." />
        ) : (
          <div className="grid gap-x-6 px-4 pb-4 sm:grid-cols-2 sm:px-5 lg:grid-cols-3">
            {r.events.map((e) => (
              <div key={e.symbol + e.date} className="flex items-baseline gap-2 border-b border-line py-1.5 text-xs">
                <span className="num w-12 shrink-0 text-dim">{day(e.date)}</span>
                <span className="font-medium">{e.symbol}</span>
                <span className="truncate text-dim">{e.what}</span>
              </div>
            ))}
          </div>
        )}
        <Explain title="Why results matter for option buyers">
          <p>
            Option premiums swell before results and usually drop sharply right after (IV crush). Buying options into results needs a move bigger than the market already
            expects — otherwise the option can lose value even when you guessed the direction right.
          </p>
        </Explain>
      </Panel>
    </>
  );
}

/* ── All stocks: liquidity & flow ────────────────────────────────────────── */

type SortKey = "symbol" | "chg" | "w" | "m" | "month" | "fut_oi" | "buyers" | "rvol" | "deliv" | "pcr" | "prem_cr" | "atm_cost";

function AllTab({ r, onOpen }: { r: StockRadar; onOpen: (s: string) => void }) {
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<{ k: SortKey; dir: 1 | -1 }>({ k: "prem_cr", dir: -1 });
  const rows = useMemo(() => {
    const needle = q.trim().toUpperCase();
    const list = r.universe.filter((u) => !needle || u.symbol.includes(needle) || (u.sector ?? "").toUpperCase().includes(needle));
    return [...list].sort((a, b) => {
      const av = a[sort.k] as number | string | null;
      const bv = b[sort.k] as number | string | null;
      if (av == null) return 1;
      if (bv == null) return -1;
      return (av > bv ? 1 : av < bv ? -1 : 0) * sort.dir;
    });
  }, [r.universe, q, sort]);
  const th = (k: SortKey, label: string, title?: string, cls = "text-right") => (
    <th className={clsx("px-2 py-2 font-medium whitespace-nowrap", cls)} title={title}>
      <button className="press hover:text-ink" onClick={() => setSort((s) => ({ k, dir: s.k === k ? ((-s.dir) as 1 | -1) : -1 }))}>
        {label}
        {sort.k === k ? (sort.dir < 0 ? " ↓" : " ↑") : ""}
      </button>
    </th>
  );
  return (
    <Panel>
      <PanelHead
        title="Liquidity & flow — every F&O stock"
        sub={`Who is buying and who is selling · futures & options as of ${day(r.as_of.fo)}${r.as_of.live_oi ? " (futures OI live today)" : ""} · delivery ${day(r.as_of.delivery)}`}
        right={
          <label className="flex items-center gap-2 rounded-full border border-line bg-bg-sunk px-3 py-1.5 text-sm">
            <Search className="size-3.5 text-dim" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Symbol or sector" className="w-36 bg-transparent outline-none placeholder:text-faint" />
          </label>
        }
      />
      <div className="overflow-x-auto">
        <table className="w-full min-w-[980px] text-sm">
          <thead>
            <tr className="border-y border-line text-left text-2xs text-dim">
              {th("symbol", "Stock", undefined, "pl-4 text-left sm:pl-5")}
              {th("chg", "Today")}
              {th("w", "1W")}
              {th("m", "1M")}
              {th("month", "Month score", "This-month model: +100 = most likely to beat the market, −100 = most likely to lag")}
              {th("fut_oi", "Futures", "Futures positioning: price × open-interest change (today live, else the last session)", "text-left")}
              {th("buyers", "Buyers", "Share of the last 10 sessions' volume traded on up days")}
              {th("rvol", "Vol ×", "Last session's volume vs its 20-day average")}
              {th("deliv", "Delivery", "Delivery % of traded quantity (usual = 5-session average)")}
              {th("pcr", "PCR", "Put/call open-interest ratio, near expiry")}
              {th("prem_cr", "Options ₹/day", "Option premium traded per day on the near expiry, ₹ crore — the liquidity grade")}
              {th("atm_cost", "ATM lot", "Cost of one lot of the at-the-money call (last close)", "pr-4 text-right sm:pr-5")}
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {rows.map((u) => (
              <UniverseLine key={u.symbol} u={u} has={!!r.stocks[u.symbol]} onOpen={onOpen} />
            ))}
          </tbody>
        </table>
      </div>
      <Explain>
        <p>
          <b>Futures</b>: price up + open interest up = <span className="text-up">long buildup</span> (fresh buyers); price down + OI up ={" "}
          <span className="text-down">short buildup</span> (fresh sellers); price up + OI down = short covering; price down + OI down = long unwinding.
        </p>
        <p>
          <b>Buyers</b> above 60% means most of the recent volume came on up days. <b>Delivery</b> well above its usual level on a move means real investors, not just intraday
          churn. <b>Options ₹/day</b>: A ≥ ₹25 Cr (tight spreads), B ≥ ₹6 Cr (tradable), C below (avoid buying options).
        </p>
      </Explain>
    </Panel>
  );
}

function UniverseLine({ u, has, onOpen }: { u: UniverseRow; has: boolean; onOpen: (s: string) => void }) {
  const ft = u.fut ? FLOW_TONE[u.fut] : undefined;
  return (
    <tr className={clsx(has && "cursor-pointer hover:bg-hover/40", u.banned && "opacity-50")} onClick={has ? () => onOpen(u.symbol) : undefined}>
      <td className="py-2 pr-2 pl-4 sm:pl-5">
        <div className="flex items-center gap-1.5">
          <span className="font-medium">{u.symbol}</span>
          {u.banned ? <Chip tone="down">Ban</Chip> : null}
          {u.event ? <span className="text-2xs text-accent" title="Results / board meeting">● {day(u.event)}</span> : null}
        </div>
        <div className="max-w-[160px] truncate text-2xs text-dim">{u.sector ?? ""}</div>
      </td>
      <td className={clsx("num px-2 text-right", tcls(u.chg))}>{pc(u.chg)}</td>
      <td className={clsx("num px-2 text-right", tcls(u.w))}>{pc(u.w)}</td>
      <td className={clsx("num px-2 text-right", tcls(u.m))}>{pc(u.m)}</td>
      <td className={clsx("num px-2 text-right font-medium", tcls(u.month))}>{u.month != null ? (u.month > 0 ? `+${u.month}` : u.month) : "—"}</td>
      <td className="px-2">
        <span className={clsx("text-xs", ft === "up" ? "text-up" : ft === "down" ? "text-down" : "text-dim")}>{u.fut ? FLOW_SHORT[u.fut] ?? u.fut : "—"}</span>
        {u.fut_oi != null ? <span className="num ml-1 text-2xs text-dim">OI {pc(u.fut_oi)}</span> : null}
      </td>
      <td className={clsx("num px-2 text-right", u.buyers == null ? "text-dim" : u.buyers >= 60 ? "text-up" : u.buyers <= 40 ? "text-down" : "")}>{u.buyers != null ? `${u.buyers}%` : "—"}</td>
      <td className={clsx("num px-2 text-right", (u.rvol ?? 0) >= 1.5 ? "text-accent" : "")}>{u.rvol != null ? `${num(u.rvol, 1)}×` : "—"}</td>
      <td className="num px-2 text-right">
        {u.deliv != null ? `${num(u.deliv, 0)}%` : "—"}
        {u.deliv_avg != null ? <span className="text-2xs text-dim"> /{num(u.deliv_avg, 0)}</span> : null}
      </td>
      <td className="num px-2 text-right">{u.pcr != null ? num(u.pcr, 2) : "—"}</td>
      <td className="num px-2 text-right">
        {u.prem_cr != null ? `₹${num(u.prem_cr, u.prem_cr < 10 ? 1 : 0)} Cr` : "—"} <LiqDot g={u.liq} />
      </td>
      <td className="num px-2 pr-4 text-right sm:pr-5">{u.atm_cost != null ? `₹${compact(u.atm_cost)}` : "—"}</td>
    </tr>
  );
}

function LiqDot({ g }: { g: string | null }) {
  if (!g) return null;
  return <span className={clsx("ml-0.5 text-2xs font-semibold", g === "A" ? "text-up" : g === "B" ? "text-ink-2" : "text-down")}>{g}</span>;
}

/* ── Shared list ─────────────────────────────────────────────────────────── */

function StockList({
  r,
  side,
  syms,
  title,
  sub,
  onOpen,
  metric,
  score,
  chips,
}: {
  r: StockRadar;
  side: Side;
  syms: string[];
  title: string;
  sub: string;
  onOpen: (s: string) => void;
  metric: (d: StockDetail) => { v: string; sub: string; cls: string };
  score?: (d: StockDetail) => number;
  chips: (d: StockDetail) => (React.ReactNode | null)[];
}) {
  return (
    <Panel>
      <PanelHead
        title={
          <span className="inline-flex items-center gap-2">
            <span className={clsx("size-2 rounded-full", side === "up" ? "bg-up" : "bg-down")} />
            {title}
          </span>
        }
        sub={sub}
      />
      {!syms.length ? (
        <Empty title="No stock qualifies right now." />
      ) : (
        <ol className="divide-y divide-line border-t border-line">
          {syms.map((s, i) => {
            const d = r.stocks[s];
            if (!d) return null;
            const m = metric(d);
            const sc = score?.(d);
            return (
              <li key={s}>
                <button onClick={() => onOpen(s)} className="press flex w-full items-center gap-3 px-4 py-2.5 text-left hover:bg-hover/40 sm:px-5">
                  <span className="num w-4 shrink-0 text-2xs text-faint">{i + 1}</span>
                  <span className="min-w-0 flex-1">
                    <span className="flex items-baseline gap-2">
                      <span className="font-semibold">{s}</span>
                      <span className="truncate text-2xs text-dim">{d.sector}</span>
                    </span>
                    <span className="mt-1 flex flex-wrap gap-1">{chips(d)}</span>
                  </span>
                  <Sparkline data={d.tech.spark.filter((x): x is number => x != null)} width={56} height={22} className="hidden shrink-0 sm:block" />
                  <span className="w-[68px] shrink-0 text-right">
                    <span className={clsx("num block text-sm font-semibold", m.cls)}>{m.v}</span>
                    <span className="block text-2xs text-dim">
                      {m.sub} · ₹{num(d.tech.price, d.tech.price < 100 ? 2 : 0)}
                    </span>
                  </span>
                  {sc != null ? (
                    <span className="w-9 shrink-0 text-right" title="This-month model score (−100…+100)">
                      <span className={clsx("num block text-xs font-semibold", tcls(sc))}>{sc > 0 ? `+${sc}` : sc}</span>
                      <span className="block text-[10px] text-faint">score</span>
                    </span>
                  ) : null}
                </button>
              </li>
            );
          })}
        </ol>
      )}
    </Panel>
  );
}

function flowChip(f: Flow | null | undefined, when: string) {
  if (!f || !f.label || f.label === "unknown") return null;
  const t = FLOW_TONE[f.label];
  return (
    <Chip key="fl" tone={t ?? "neutral"} title={f.words}>
      {FLOW_SHORT[f.label] ?? f.label} {when}
    </Chip>
  );
}
function buyersChip(d: StockDetail) {
  const b = d.tech.buyers_pct;
  if (b == null) return null;
  return (
    <Chip key="by" tone={b >= 60 ? "up" : b <= 40 ? "down" : "neutral"} title="Share of the last 10 sessions' volume on up days">
      Buyers {b}%
    </Chip>
  );
}
function newsChip(d: StockDetail) {
  const n = d.news_tone;
  if (!n || !n.v) return null;
  return (
    <Chip key="nw" tone={n.v > 0 ? "up" : "down"} title={d.ai?.catalyst || "news tone"}>
      News {n.v > 0 ? "+" : "−"}
    </Chip>
  );
}
function eventChip(d: StockDetail) {
  if (!d.event) return null;
  return (
    <Chip key="ev" tone="accent" title={d.event.what}>
      Results {day(d.event.date)}
    </Chip>
  );
}
function liqChip(d: StockDetail) {
  const g = d.opt?.liquidity;
  if (!g) return null;
  return (
    <Chip key="lq" tone={g === "A" ? "neutral" : "info"} title={d.opt?.liq_words}>
      Liq {g}
    </Chip>
  );
}

/* ── One stock ───────────────────────────────────────────────────────────── */

const LAYER_LABEL: Record<string, string> = {
  trend: "Trend",
  momentum_week: "Momentum · week",
  momentum_month: "Momentum · month",
  futures_week: "Futures positioning",
  volume: "Volume & delivery",
  options: "Option writers",
  levels_week: "20-day range",
  levels_month: "52-week range",
  sector: "Sector",
};

function StockSheet({ d, r, capital }: { d: StockDetail; r: StockRadar; capital: number | null }) {
  const t = d.tech;
  const member: { label: string; tone: "up" | "down" | "neutral" }[] = [];
  const pos = (k: "month" | "week" | "news", s: Side) => r.lists[k][s].indexOf(d.symbol);
  if (pos("month", "up") >= 0) member.push({ label: `Month: likely higher #${pos("month", "up") + 1}`, tone: "up" });
  if (pos("month", "down") >= 0) member.push({ label: `Month: likely lower #${pos("month", "down") + 1}`, tone: "down" });
  if (pos("week", "up") >= 0) member.push({ label: `Week: top gainer #${pos("week", "up") + 1}`, tone: "up" });
  if (pos("week", "down") >= 0) member.push({ label: `Week: top loser #${pos("week", "down") + 1}`, tone: "down" });
  if (pos("news", "up") >= 0) member.push({ label: "News: could lift", tone: "up" });
  if (pos("news", "down") >= 0) member.push({ label: "News: could hurt", tone: "down" });
  const why = d.ai?.why || d.why_month || d.move?.text;
  const buyers = t.buyers_pct;
  return (
    <div className="space-y-4 pb-2">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="num text-[26px] font-semibold tracking-[-0.03em]">₹{num(t.price, t.price < 100 ? 2 : 1)}</div>
          <div className="flex flex-wrap gap-x-3 text-xs">
            <span className={tcls(t.change_pct)}>Today {pc(t.change_pct, 2)}</span>
            <span className={tcls(t.ret_1w)}>1W {pc(t.ret_1w)}</span>
            <span className={tcls(t.ret_1m)}>1M {pc(t.ret_1m)}</span>
            <span className={tcls(t.mom_12_1)}>12M {pc(t.mom_12_1, 0)}</span>
          </div>
        </div>
        <Sparkline data={t.spark.filter((x): x is number => x != null)} width={140} height={40} />
      </div>
      <div className="flex flex-wrap gap-1.5">
        {member.map((m) => (
          <Chip key={m.label} tone={m.tone}>
            {m.label}
          </Chip>
        ))}
        {d.banned ? <Chip tone="down">In F&amp;O ban — no new positions</Chip> : null}
        {d.event ? (
          <Chip tone="accent">
            {d.event.what.slice(0, 40)} · {day(d.event.date)}
          </Chip>
        ) : null}
      </div>
      {why ? <p className="text-sm leading-relaxed text-ink">{why}</p> : null}
      {d.ai?.risk ? <p className="text-xs text-dim">Risk: {d.ai.risk}</p> : null}

      <Section title="Buyers vs sellers">
        {buyers != null ? (
          <div>
            <div className="flex h-2.5 overflow-hidden rounded-full">
              <div className="bg-up" style={{ width: `${buyers}%` }} />
              <div className="bg-down" style={{ width: `${100 - buyers}%` }} />
            </div>
            <div className="mt-1 flex justify-between text-2xs">
              <span className="text-up">Buyers {buyers}%</span>
              <span className="text-dim">share of the last 10 sessions&apos; volume</span>
              <span className="text-down">Sellers {100 - buyers}%</span>
            </div>
          </div>
        ) : null}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          <Stat k="Volume vs 20-day avg" v={t.rvol != null ? `${num(t.rvol, 1)}×` : "—"} sub={t.avg_volume ? `avg ${compact(t.avg_volume)} shares` : undefined} />
          <Stat k="Delivery" v={d.deliv ? `${num(d.deliv.pct, 0)}%` : "—"} sub={d.deliv?.avg != null ? `usual ${num(d.deliv.avg, 0)}%` : undefined} />
          <Stat k="Futures OI" v={d.fut.day?.oi != null ? `${compact(d.fut.day.oi)} lots` : "—"} sub={d.fut.day?.oi_chg != null ? `${d.fut.day.oi_chg > 0 ? "+" : ""}${compact(d.fut.day.oi_chg)} today` : undefined} />
        </div>
        <FlowLine f={d.fut.day} when={d.fut.day?.live ? "Today (live)" : "Last session"} />
        <FlowLine f={d.fut.week} when="Last 5 sessions" />
      </Section>

      {d.opt ? (
        <Section title="Options">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
            <Stat k={`Liquidity grade ${d.opt.liquidity}`} v={`₹${num(d.opt.premium_cr, 1)} Cr/day`} sub={`${compact(d.opt.volume)} contracts`} />
            <Stat k="Put/call OI" v={num(d.opt.pcr, 2)} sub={d.opt.writers != null ? (d.opt.writers > 0.01 ? "puts being written" : d.opt.writers < -0.01 ? "calls being written" : "balanced") : undefined} />
            <Stat k="Support · resistance" v={`${num(d.opt.put_wall, 0)} · ${num(d.opt.call_wall, 0)}`} sub="biggest put / call OI" />
            <Stat k={`ATM ${num(d.opt.atm, 0)} CE`} v={rs(d.opt.ce?.close)} sub={d.opt.ce?.close != null ? `lot ${d.opt.lot} = ${rs((d.opt.ce.close ?? 0) * d.opt.lot)}` : undefined} />
            <Stat k={`ATM ${num(d.opt.atm, 0)} PE`} v={rs(d.opt.pe?.close)} sub={d.opt.pe?.close != null ? `lot ${d.opt.lot} = ${rs((d.opt.pe.close ?? 0) * d.opt.lot)}` : undefined} />
            <Stat k="Expiry used" v={day(d.opt.expiry)} sub={d.opt.liq_words.split(" — ")[0]} />
          </div>
        </Section>
      ) : null}

      {Object.entries(d.ideas).map(([k, idea]) => (idea ? <IdeaBox key={k} kind={k} idea={idea} capital={capital} /> : null))}

      <Section title="What the data says">
        <ul className="space-y-2">
          {Object.entries(LAYER_LABEL).map(([k, label]) => {
            const l = d.layers[k];
            if (!l) return null;
            return (
              <li key={k} className="grid grid-cols-[110px_minmax(0,1fr)] items-start gap-3">
                <div>
                  <div className="text-2xs text-dim">{label}</div>
                  <ToneBar value={l.v ?? 0} className="mt-1" />
                </div>
                <div className="text-xs leading-snug text-ink-2">{l.text}</div>
              </li>
            );
          })}
        </ul>
      </Section>

      {d.news.length || d.filings.length ? (
        <Section title="News & filings (7 days)">
          <ul className="space-y-2">
            {d.filings.map((f) => (
              <li key={f.date + f.what} className="text-xs">
                <span className="num text-dim">{day(f.date)}</span> <Chip>NSE</Chip>{" "}
                {f.link ? (
                  <a href={f.link} target="_blank" rel="noreferrer" className="text-ink hover:text-accent">
                    {f.what}
                  </a>
                ) : (
                  f.what
                )}
                {f.text ? <div className="mt-0.5 text-dim">{f.text}</div> : null}
              </li>
            ))}
            {d.news.map((n) => (
              <li key={n.title} className="text-xs">
                <span className="num text-dim">{day(n.date)}</span>{" "}
                {n.link ? (
                  <a href={n.link} target="_blank" rel="noreferrer" className="text-ink hover:text-accent">
                    {n.title}
                  </a>
                ) : (
                  n.title
                )}
                {n.source ? <span className="text-dim"> · {n.source}</span> : null}
              </li>
            ))}
          </ul>
          {d.news_tone ? (
            <p className="text-2xs text-dim">
              Read by {d.news_tone.source === "ai" ? r.ai_model ?? "AI" : "keywords (AI unavailable)"}:{" "}
              {d.news_tone.v > 0 ? "positive" : d.news_tone.v < 0 ? "negative" : "nothing material"}.
            </p>
          ) : null}
        </Section>
      ) : null}
      <p className="text-2xs text-dim">
        Prices {r.as_of.prices_live ? "live (Yahoo, ~15 min delayed)" : `as of ${day(r.as_of.prices)}`} · F&amp;O data {day(r.as_of.fo)} · Research tool, not investment advice.
      </p>
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-2.5 rounded-2xl border border-line bg-card p-3.5">
      <h3 className="eyebrow">{title}</h3>
      {children}
    </section>
  );
}

function FlowLine({ f, when }: { f: Flow | null | undefined; when: string }) {
  if (!f || f.label === "unknown") return null;
  const t = FLOW_TONE[f.label];
  return (
    <div className="text-xs leading-snug">
      <span className="text-dim">{when}: </span>
      <span className={clsx("font-medium", t === "up" ? "text-up" : t === "down" ? "text-down" : "text-ink")}>{FLOW_SHORT[f.label] ?? f.label}</span>
      <span className="text-dim">
        {" "}
        (price {pc(f.price_pct)}, OI {pc(f.oi_pct)}){f.rollover ? " · expiry rollover inside, read lightly" : ""}
      </span>
      <div className="text-ink-2">{f.words}</div>
    </div>
  );
}

function IdeaBox({ kind, idea, capital }: { kind: string; idea: Idea; capital: number | null }) {
  const over = capital != null && idea.lot_cost != null && idea.lot_cost > capital;
  return (
    <section className={clsx("space-y-1.5 rounded-2xl border p-3.5", idea.kind === "CE" ? "border-[#9cc29a40] bg-up-muted/40" : "border-[#e58c7a40] bg-down-muted/40")}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="eyebrow">Option idea · {kind === "month" ? "this month" : "news"}</h3>
        {capital != null && idea.lot_cost != null ? <Chip tone={over ? "down" : "neutral"}>{over ? `1 lot > your ₹${num(capital, 0)}` : "1 lot fits your capital"}</Chip> : null}
      </div>
      <div className="text-[15px] font-semibold">
        BUY {num(idea.strike, idea.strike < 100 ? 1 : 0)} {idea.kind} · {day(idea.expiry)}
      </div>
      <div className="text-xs text-ink-2">
        Last close {rs(idea.premium)} · lot {idea.lot} = <b>{rs(idea.lot_cost)}</b> · OI {compact(idea.oi)} lots · traded {compact(idea.vol)}
      </div>
      <div className="text-xs text-ink-2">The {idea.invalid_words}.</div>
      {idea.event_warning ? <div className="text-xs text-accent">⚠ {idea.event_warning}</div> : null}
      <div className="text-2xs text-dim">At-the-money, on an expiry that leaves time for the move. Check the live bid/ask before buying.</div>
    </section>
  );
}
